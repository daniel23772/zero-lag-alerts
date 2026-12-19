"""Persistent trading state: load from disk, save atomically."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, Union

STATE_VERSION = 1


class StateError(Exception):
    """Raised when the saved state cannot be read safely."""


def empty_state() -> Dict[str, Any]:
    return {"version": STATE_VERSION, "instruments": {}}


def load_state(path: Union[str, Path]) -> Dict[str, Any]:
    """Load the state file. A missing file gives a safe empty state.

    A corrupt or unreadable file raises StateError. It is never silently
    replaced, because that would drop an open position and the alert history.
    """
    state_path = Path(path)
    if not state_path.exists():
        return empty_state()
    try:
        text = state_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise StateError(f"cannot read state file {state_path}: {exc}") from exc
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise StateError(f"state file {state_path} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise StateError(f"state file {state_path} must contain a JSON object")
    instruments = data.setdefault("instruments", {})
    if not isinstance(instruments, dict):
        raise StateError(f"state file {state_path}: 'instruments' must be an object")
    data.setdefault("version", STATE_VERSION)
    return data


def save_state(path: Union[str, Path], state: Dict[str, Any]) -> None:
    """Write the state to disk atomically (temp file + replace)."""
    state_path = Path(path)
    if not isinstance(state, dict):
        raise StateError("state must be a dict")
    state_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = state_path.with_name(state_path.name + ".tmp")
    text = json.dumps(state, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    try:
        tmp_path.write_text(text, encoding="utf-8")
        os.replace(tmp_path, state_path)
    except OSError as exc:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise StateError(f"cannot write state file {state_path}: {exc}") from exc
