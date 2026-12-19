"""Monitoring run and the long-running worker.

One run: load config -> load state -> connect to Deriv -> fetch closed candles ->
evaluate direction/entry/exit -> send Telegram alerts -> save state -> exit.
`python -m src.main` does one run.

`python -m src.main --worker` keeps running inside one job: one run every 5
minutes for --duration-minutes, a state/config commit after each run, and a
dispatch of the next worker run with GITHUB_TOKEN at start. GitHub's `schedule`
event is best-effort (in December 2026 scheduled runs for this repository
started hours late or not at all). `workflow_dispatch` always creates a run,
also with GITHUB_TOKEN, and the concurrency queue starts the successor when
this job ends. The `schedule` trigger stays as a fallback.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests

from . import alerts, commands, config as config_module, market, state as state_module
from .deriv import DerivClient, DerivError
from .strategy import evaluate_instrument
from .telegram import TelegramError, send_telegram_message

try:
    from dotenv import load_dotenv
except ImportError:  # python-dotenv is optional for local runs
    def load_dotenv(*args, **kwargs):  # type: ignore
        return False

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = ROOT / "config" / "config.json"
DEFAULT_STATE = ROOT / "state" / "trading_state.json"
PROCESSED_LIMIT = 500
DEFAULT_INTERVAL_SECONDS = 300
# A job is cancelled after 6 hours (360 minutes). 330 leaves a margin.
DEFAULT_DURATION_MINUTES = 330
WORKFLOW_FILE = "monitor.yml"
TRACKED_PATHS = ("state/trading_state.json", "config/config.json")
COMMIT_MESSAGE = "chore: update trading state and config [skip ci]"
GITHUB_API = "https://api.github.com"

logger = logging.getLogger("src.main")


def utc_iso(epoch: Optional[float] = None) -> str:
    moment = datetime.now(timezone.utc) if epoch is None else datetime.fromtimestamp(epoch, tz=timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Zero Lag major-trend alert monitor (Gold and Bitcoin).")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG), help="path to config.json")
    parser.add_argument("--state", default=str(DEFAULT_STATE), help="path to trading_state.json")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="fetch data and print alerts without sending Telegram messages or saving state",
    )
    parser.add_argument(
        "--worker",
        action="store_true",
        help="run one pass every --interval-seconds for --duration-minutes, commit state, and dispatch the next worker run",
    )
    parser.add_argument(
        "--interval-seconds",
        type=int,
        default=DEFAULT_INTERVAL_SECONDS,
        help="worker: time between passes (minimum 60)",
    )
    parser.add_argument(
        "--duration-minutes",
        type=int,
        default=DEFAULT_DURATION_MINUTES,
        help="worker: how long this job keeps running",
    )
    return parser


async def collect_instruments(
    client: DerivClient,
    cfg: Dict[str, Any],
    state_doc: Dict[str, Any],
    now_epoch: float,
    now_iso: str,
    notes: List[str],
) -> Tuple[List[alerts.Signal], List[str]]:
    """Evaluate every enabled instrument. One instrument cannot block the other."""
    new_signals: List[alerts.Signal] = []
    errors: List[str] = []
    active_symbols: Optional[List[Dict[str, Any]]] = None

    for key, inst_cfg in cfg["instruments"].items():
        if not inst_cfg["enabled"]:
            notes.append(f"{key}: disabled in config")
            continue
        try:
            if active_symbols is None:
                active_symbols = await client.active_symbols()
            symbol = market.resolve_symbol(key, inst_cfg["symbol"], active_symbols)
            needed = sorted({inst_cfg["direction_timeframe"], inst_cfg["entry_timeframe"]})
            count = market.fetch_count(inst_cfg["length"])
            candles_by_tf: Dict[str, List[Dict[str, Any]]] = {}
            seconds_by_tf: Dict[str, int] = {}
            for tf in needed:
                seconds = market.timeframe_seconds(tf)
                seconds_by_tf[tf] = seconds
                raw = await client.candles(symbol, seconds, count)
                candles_by_tf[tf] = market.normalize_closed_candles(raw, seconds, now_epoch, symbol)

            existing = state_doc["instruments"].get(key)
            result = evaluate_instrument(
                instrument_key=key,
                instrument_config=inst_cfg,
                instrument_state=existing,
                candles_by_tf=candles_by_tf,
                timeframe_seconds=seconds_by_tf,
                now_iso=now_iso,
            )
            result.state["symbol"] = symbol
            result.state["alert_name"] = inst_cfg["alert_name"]
            state_doc["instruments"][key] = result.state
            notes.extend(result.notes)
            notes.append(
                f"{key}: symbol={symbol} position={result.state.get('position')} "
                f"trends={result.state.get('trends')}"
            )
            new_signals.extend(result.signals)
        except Exception as exc:  # noqa: BLE001 - isolate instruments from each other
            message = f"{key}: {type(exc).__name__}: {exc}"
            errors.append(message)
            logger.error("instrument failed: %s", message)
    return new_signals, errors


async def run_once(args: argparse.Namespace) -> int:
    cfg = config_module.load_config(args.config)
    state_path = Path(args.state)
    state_doc = state_module.load_state(state_path)

    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not args.dry_run and (not token or not chat_id):
        logger.error("TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID must be set (or use --dry-run)")
        return 1

    # Telegram commands (/help, /config, /set, /enable, /disable, /reset) are
    # read before the instruments run, so a change is used in the same run.
    if not args.dry_run:
        try:
            cfg, command_count = commands.process_telegram_commands(
                cfg, state_doc, args.config, token, chat_id
            )
        except TelegramError as exc:
            logger.warning("Telegram command check failed: %s", exc)
        else:
            if command_count:
                logger.info("read %d Telegram update(s)", command_count)
                state_module.save_state(state_path, state_doc)

    notes: List[str] = []
    errors: List[str] = []
    new_signals: List[alerts.Signal] = []

    try:
        async with DerivClient() as client:
            now_epoch = await client.server_time()
            now_iso = utc_iso(now_epoch)
            logger.info("Deriv server time: %s", now_iso)
            new_signals, errors = await collect_instruments(
                client, cfg, state_doc, now_epoch, now_iso, notes
            )
    except DerivError as exc:
        logger.error("Deriv connection failed: %s", exc)
        return 1

    for note in notes:
        logger.info(note)

    # Outbox: alerts left pending by an earlier failed send, then new signals.
    outbox: List[Tuple[str, Dict[str, Any]]] = []
    for key, inst_state in state_doc["instruments"].items():
        for entry in list(inst_state.get("pending_alerts", [])):
            if isinstance(entry, dict) and entry.get("id"):
                outbox.append((key, entry))
    for signal in new_signals:
        inst_state = state_doc["instruments"].setdefault(signal.instrument, {})
        entry = alerts.enqueue_alert(inst_state, signal, now_iso)
        outbox.append((signal.instrument, entry))

    if args.dry_run:
        if not outbox:
            print("DRY RUN: no alerts for this run")
        for _, entry in outbox:
            print("----- DRY RUN: would send to Telegram -----")
            print(entry["text"])
        if errors:
            logger.error("finished with errors: %s", "; ".join(errors))
        return 1 if errors else 0

    delivery_failed = False
    for key, entry in outbox:
        inst_state = state_doc["instruments"][key]
        # Defensive: never send something that was already delivered.
        if entry["id"] in alerts.processed_ids(inst_state) and entry["id"] not in alerts.pending_ids(inst_state):
            continue
        try:
            send_telegram_message(entry["text"], token, chat_id)
        except TelegramError as exc:
            logger.error("Telegram delivery failed for %s (%s): %s", key, entry["id"], exc)
            delivery_failed = True
            break
        alerts.mark_delivered(inst_state, entry["id"], now_iso)
        alerts.trim_processed(inst_state, PROCESSED_LIMIT)
        logger.info("sent alert %s (%s)", entry["id"], key)

    state_module.save_state(state_path, state_doc)

    if errors:
        logger.error("finished with errors: %s", "; ".join(errors))
    if delivery_failed:
        logger.error("some alerts are still pending and will be retried on the next run")
    return 1 if (errors or delivery_failed) else 0


def worker_sleep(seconds: float) -> None:
    time.sleep(seconds)


def worker_monotonic() -> float:
    return time.monotonic()


def _short(text: str, limit: int = 300) -> str:
    return " ".join((text or "").split())[:limit]


def worker_run_pass(config_path: str, state_path: str, dry_run: bool) -> int:
    """Run one finite pass (same code as `python -m src.main`)."""
    argv = ["--config", config_path, "--state", state_path]
    if dry_run:
        argv.append("--dry-run")
    pass_args = build_parser().parse_args(argv)
    try:
        return asyncio.run(run_once(pass_args))
    except Exception:  # noqa: BLE001 - one failed pass must not stop the worker
        logger.exception("monitor pass failed")
        return 1


def _git(*argv: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *argv], cwd=str(ROOT), capture_output=True, text=True, timeout=120
    )


def worker_commit_state_and_config() -> bool:
    """Commit and push state/config when they changed. Returns True when pushed."""
    try:
        status = _git("status", "--porcelain", "--", *TRACKED_PATHS)
    except Exception as exc:  # noqa: BLE001
        logger.warning("git status failed: %s", exc)
        return False
    if status.returncode != 0:
        logger.warning("git status failed: %s", _short(status.stderr))
        return False
    if not status.stdout.strip():
        return False

    branch = os.environ.get("GITHUB_REF_NAME", "").strip() or "main"
    add = _git("add", "--", *TRACKED_PATHS)
    if add.returncode != 0:
        logger.warning("git add failed: %s", _short(add.stderr))
        return False
    commit = _git(
        "-c",
        "user.name=github-actions[bot]",
        "-c",
        "user.email=41898282+github-actions[bot]@users.noreply.github.com",
        "commit",
        "-m",
        COMMIT_MESSAGE,
    )
    if commit.returncode != 0:
        logger.warning("git commit failed: %s", _short(commit.stderr or commit.stdout))
        return False
    pull = _git("pull", "--rebase", "--autostash", "origin", branch)
    if pull.returncode != 0:
        logger.warning("git pull --rebase failed: %s", _short(pull.stderr or pull.stdout))
        return False
    push = _git("push", "origin", f"HEAD:{branch}")
    if push.returncode != 0:
        logger.warning("git push failed: %s", _short(push.stderr or push.stdout))
        return False
    logger.info("committed and pushed state/config")
    return True


def _github_headers(token: str) -> dict:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def worker_workflow_is_active(
    session: Any, repo: str, workflow: str, token: str
) -> Optional[bool]:
    response = session.get(
        f"{GITHUB_API}/repos/{repo}/actions/workflows/{workflow}",
        headers=_github_headers(token),
        timeout=20,
    )
    if response.status_code != 200:
        logger.warning("could not read workflow state (HTTP %s)", response.status_code)
        return None
    try:
        return response.json().get("state") == "active"
    except ValueError:
        return None


def worker_dispatch_workflow(
    session: Any, repo: str, workflow: str, ref: str, token: str
) -> bool:
    response = session.post(
        f"{GITHUB_API}/repos/{repo}/actions/workflows/{workflow}/dispatches",
        headers=_github_headers(token),
        json={"ref": ref},
        timeout=20,
    )
    if response.status_code != 204:
        logger.warning(
            "workflow dispatch failed (HTTP %s): %s", response.status_code, _short(response.text)
        )
        return False
    return True


def worker_dispatch_successor(
    session: Optional[Any] = None, workflow: str = WORKFLOW_FILE
) -> Optional[bool]:
    """Queue the next worker run now, so it starts when this job ends.

    Uses GITHUB_TOKEN from the workflow. workflow_dispatch always creates a run,
    also when the token is GITHUB_TOKEN. Returns True when dispatched, False on
    failure, and None when not applicable (local run, or the workflow is
    disabled - that is the off switch for the chain).
    """
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    if not token or not repo:
        return None
    ref = os.environ.get("GITHUB_REF_NAME", "").strip() or "main"
    sender = session or requests
    try:
        active = worker_workflow_is_active(sender, repo, workflow, token)
        if active is False:
            logger.info("workflow is disabled: not dispatching a successor run")
            return None
        if active is None:
            return False
        if worker_dispatch_workflow(sender, repo, workflow, ref, token):
            logger.info("dispatched the next worker run for %s (%s)", repo, ref)
            return True
    except requests.RequestException as exc:
        logger.warning("could not dispatch the next worker run: %s", type(exc).__name__)
    return False


def run_worker(args: argparse.Namespace) -> int:
    interval = max(60, int(args.interval_seconds))
    duration_seconds = max(0, int(args.duration_minutes)) * 60
    started = worker_monotonic()

    candidate: Optional[bool] = None
    if not args.dry_run:
        candidate = worker_dispatch_successor()

    passes = 0
    failures = 0
    while True:
        passes += 1
        rc = worker_run_pass(args.config, args.state, args.dry_run)
        if rc != 0:
            failures += 1
        if not args.dry_run:
            worker_commit_state_and_config()
            if candidate is False:
                candidate = worker_dispatch_successor()

        next_at = started + passes * interval
        if next_at - started > duration_seconds:
            break
        delay = next_at - worker_monotonic()
        if delay > 0:
            worker_sleep(delay)

    logger.info(
        "worker stopped after %d pass(es) in %.0f minute(s); %d pass(es) had errors",
        passes,
        (worker_monotonic() - started) / 60.0,
        failures,
    )
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    load_dotenv(ROOT / ".env", override=False)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)sZ %(levelname)s %(name)s: %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
    )
    args = build_parser().parse_args(argv)
    try:
        if args.worker:
            return run_worker(args)
        return asyncio.run(run_once(args))
    except (config_module.ConfigError, state_module.StateError) as exc:
        logger.error("%s", exc)
        return 1
    except KeyboardInterrupt:
        return 0
    except Exception:  # noqa: BLE001 - a workflow run must fail loudly, not silently
        logger.exception("unexpected error")
        return 1


if __name__ == "__main__":
    sys.exit(main())
