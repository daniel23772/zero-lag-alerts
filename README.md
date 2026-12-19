# Zero Lag Alerts - Gold and Bitcoin

A read-only alert system for **Gold** and **Bitcoin**.

- Market data: **Deriv** public WebSocket API (no account or key needed).
- Indicator: original **AlgoAlpha Zero Lag Trend Signals (MTF)** major-trend logic.
- Strategy: higher-timeframe direction filter (default Daily), entry timeframe (default 4H), and two exit modes.
- Alerts: **Telegram** (BUY, SELL, CLOSE BUY, CLOSE SELL).
- Settings: edit `config/config.json`, or send `/help` to the bot and change settings from Telegram.
- Runs on **GitHub Actions**. One worker job checks the market every 5 minutes for about 5.5 hours, then the next worker job starts. No paid server.
- It never sends orders to Deriv. You trade manually.

> **Read "TradingView parity status" below before you use the alerts with real money.**
> One limitation is important: Deriv gives only about one year of history, so the
> Gold daily chart is not fully warmed up yet. Details are in that section.

---

## 1. What the alerts mean

Only **major trend transitions** of the original AlgoAlpha indicator are used.
The small "Entry" arrows of the original script are continuation signals. They are
not implemented and never alert.

Example entry alert:

```text
XAUUSD | 4H
ZERO LAG MAJOR TREND

SELL

Direction: BEARISH
Entry Signal: CONFIRMED
Candle closed: 2026-12-18 20:00 UTC
```

Example close alert (exit on the 4H entry timeframe):

```text
XAUUSD | 4H
ZERO LAG MAJOR TREND

CLOSE SELL

Reason: 4H major bullish transition
Candle closed: 2026-12-18 20:00 UTC
```

Example close alert (exit on the Daily direction timeframe):

```text
BTCUSD | 1D
ZERO LAG MAJOR TREND

CLOSE SELL

Reason: Daily major bullish transition
Candle closed: 2026-12-19 00:00 UTC
```

`CLOSE BUY` closes a long position. `CLOSE SELL` closes a short position.
Alerts use confirmed closed candles only. The still-forming candle is always removed.

## 2. Strategy rules

| Item | Rule |
|---|---|
| Direction timeframe | Default `1D`. Decides which side may be traded. |
| Entry timeframe | Default `4H`. Gives BUY / SELL on a new major transition. |
| Exit mode `entry_timeframe` | Opposite major transition on the entry timeframe closes the position. |
| Exit mode `direction_timeframe` | Opposite major transition on the direction timeframe closes the position. |
| BUY | Direction timeframe is bullish and the entry timeframe has a new confirmed major bullish transition. |
| SELL | Direction timeframe is bearish and the entry timeframe has a new confirmed major bearish transition. |
| Opposite signal | Closes an open position. It never opens a reverse position on the same candle. |
| Open position | A new position is never opened while another position is active. |
| Re-entry | Allowed after a close: a later major transition that agrees with the direction timeframe opens again. |
| Direction flip with an open position | The position is kept until the configured exit condition is met. The configured exit mode is never overridden. |
| Initial trend value | `0` (neutral). No entry is allowed while the direction timeframe is neutral. |
| Continuation signals | Never used. |
| Confirmation | Closed candles only. |

When Gold is closed (weekends), no new Gold candle appears, so no Gold signal is produced.

## 3. Project structure

```text
zero-lag-alerts/
├── .github/workflows/monitor.yml   # GitHub Actions worker workflow
├── config/config.json              # global + per-instrument settings
├── src/
│   ├── deriv.py                    # read-only Deriv WebSocket client
│   ├── zero_lag.py                 # original AlgoAlpha calculations
│   ├── strategy.py                 # direction / entry / exit logic
│   ├── alerts.py                   # signal text + duplicate bookkeeping
│   ├── commands.py                 # Telegram commands (/help, /config, /set, /reset)
│   ├── telegram.py                 # Telegram Bot API sender and update reader
│   ├── state.py                    # persistent state load/save
│   ├── market.py                   # timeframes, symbol discovery, candle checks
│   ├── config.py                   # configuration validation
│   └── main.py                     # one monitoring run, or the 5-minute worker loop (--worker)
├── state/trading_state.json        # committed state (updated by the workflow)
├── tests/                          # automated tests (pytest)
├── requirements.txt
├── .env.example
├── .gitignore
└── README.md
```

## 4. Configuration

All settings are in `config/config.json`. There are two levels:

1. `global` - defaults for both instruments.
2. `instruments.gold` / `instruments.bitcoin` - independent settings for each instrument.

```json
{
  "global": {
    "monitor_interval": 300,
    "length": 70,
    "band_multiplier": 1.2,
    "confirmation": "candle_close",
    "major_signals_only": true,
    "continuations": false,
    "duplicate_protection": true
  },
  "instruments": {
    "gold": {
      "enabled": true,
      "symbol": "AUTO_DISCOVER",
      "alert_name": "XAUUSD",
      "direction_timeframe": "1D",
      "entry_timeframe": "4H",
      "exit_mode": "entry_timeframe",
      "length": 70,
      "band_multiplier": 1.2
    },
    "bitcoin": {
      "enabled": true,
      "symbol": "AUTO_DISCOVER",
      "alert_name": "BTCUSD",
      "direction_timeframe": "1D",
      "entry_timeframe": "4H",
      "exit_mode": "direction_timeframe",
      "length": 70,
      "band_multiplier": 1.2
    }
  }
}
```

- `global.length` / `global.band_multiplier` are the defaults. An instrument value overrides them. If an instrument has no `length` / `band_multiplier` key, the global value is used.
- `enabled`: `false` turns an instrument off without deleting its settings.
- `symbol`: `AUTO_DISCOVER` finds the Deriv symbol, or you can type a Deriv symbol directly (for example `frxXAUUSD`).
- `alert_name`: name printed in the Telegram alert.
- `direction_timeframe`, `entry_timeframe`: any supported Deriv timeframe: `1m, 2m, 3m, 5m, 10m, 15m, 20m, 30m, 1H, 2H, 4H, 8H, 1D`.
- `exit_mode`: exactly `entry_timeframe` or `direction_timeframe`. Any other value is rejected.
- `alert_name` is optional (defaults `XAUUSD` / `BTCUSD`).
- Only `gold` and `bitcoin` are allowed. Continuations, intrabar signals and disabled duplicate protection are rejected by the config check. The run stops with a clear error instead of silently changing your settings.

Check interval: `monitor_interval` is 300 seconds. The workflow runs `python -m src.main --worker --interval-seconds 300 --duration-minutes 330`: one monitor pass every 5 minutes for about 5.5 hours, then the next worker job starts. See section 8.

## 5. Market data (Deriv)

- Endpoint: `wss://api.derivws.com/trading/v1/options/ws/public` (public market data, no authentication, no trading requests). The older endpoint (`ws.derivws.com`) is used only as a fallback if the first one fails.
- Symbol discovery uses Deriv's `active_symbols` list. With today's data:
  - Gold -> `frxXAUUSD` (Gold/USD, commodities market). The "Gold Basket" synthetic symbol is never chosen.
  - Bitcoin -> `cryBTCUSD` (BTC/USD, cryptocurrency market).
- Candles come from Deriv `ticks_history` with `style=candles`, `granularity` 14400 (4H) or 86400 (1D).
- A candle is used only when `epoch + candle_seconds <= Deriv server time`. The forming candle is always dropped.
- The client validates candle rows (prices present, finite, positive, high >= low), removes duplicates and sorts by time.
- History limit: Deriv returns about one year of candles. On 2026-12-19:
  - Gold daily: 259 closed candles. Bitcoin daily: about 365. 4H: several hundred to about 2,000.
  - Because of this limit, the practical maximum `length` is about **85 for Gold daily** and **120 for Bitcoin daily**. Larger values fail with a clear error ("not enough closed candles"). 4H supports much larger lengths.
- Gold 4H candles follow Deriv's market hours. The daily epochs are 00:00 UTC; the first candle returned can be a partial market-open candle. The program uses the Deriv candles exactly as given.

## 6. Indicator and TradingView parity status

### What is implemented

From the original Pine Script v5 source of **"Zero Lag Trend Signals (MTF) [AlgoAlpha]"** (TradingView script `tHK4O1Fi`, MPL-2.0):

```pine
lag = math.floor((length - 1) / 2)
zlema = ta.ema(src + (src - src[lag]), length)
volatility = ta.highest(ta.atr(length), length * 3) * mult
var trend = 0
if ta.crossover(close, zlema + volatility)
    trend := 1
if ta.crossunder(close, zlema - volatility)
    trend := -1
```

Major transitions are `ta.crossover(trend, 0)` (bullish) and `ta.crossunder(trend, 0)` (bearish).
The small arrows (`ta.crossover(close, zlema) and trend == 1 and trend[1] == 1`, and the bearish mirror) are continuation signals and are excluded.

Pine function behavior used in `src/zero_lag.py`:

- `ta.ema`: `alpha = 2 / (length + 1)`, seeded by the first non-`na` value of the adjusted source (not an SMA).
- `ta.atr(length)` = `ta.rma(ta.tr(true), length)`: true range with `high - low` on the first bar; RMA seeded by the SMA of the first `length` true-range values, then Wilder smoothing `alpha = 1 / length`.
- `ta.highest(source, length)`: TradingView skips `na` values in the source and returns the highest of the last `length` non-`na` values. It has a value from bar index `length - 1` onward. This rule is covered by a test that uses values published from a TradingView parity test.
- `ta.crossover` / `ta.crossunder`: current comparison true and previous comparison false. Comparisons with `na` are false, so the first signal cannot occur before a previous valid band exists.
- With these rules, the first major transition can occur on bar index `3 * length` (211 bars needed for length 70).

### Source check against the original script

The original Pine Script TXT file from AlgoAlpha was received on 2026-12-19 and checked against `src/zero_lag.py`:

- Inputs: `length = 70`, `mult = 1.2`, `src = close` (the defaults match `config/config.json`).
- `lag = math.floor((length - 1) / 2)` -> `floor((length - 1) / 2)` in Python.
- `zlema = ta.ema(src + (src - src[lag]), length)` -> `ema_pine` on `close + (close - close[lag])`.
- `volatility = ta.highest(ta.atr(length), length * 3) * mult` -> `rolling_highest(atr_pine(...), length * 3) * mult`.
- Trend changes: `ta.crossover(close, zlema + volatility)` sets `1`; `ta.crossunder(close, zlema - volatility)` sets `-1` -> same in `compute`.
- Major trend alerts: `ta.crossover(trend, 0)` and `ta.crossunder(trend, 0)` -> `major` values `1` and `-1` in `compute`.
- Multi-timeframe trends: `request.security(syminfo.tickerid, tX, trend)` -> the trend computed on closed candles of each configured timeframe.
- The small entry arrows (`ta.crossover(close, zlema) and trend == 1 and trend[1] == 1` and the bearish mirror) are not used, as requested.
- Table, plots, colors and alert message text are display-only and are not used.

No difference was found between the original script formulas and `src/zero_lag.py`.

### What is NOT verified yet

**The Python output has not been compared candle-for-candle with your TradingView chart.**
TradingView chart exports were not available. The formulas match the original source, but
only a side-by-side numeric test on the same candles can prove that the outputs are equal.

Two data limits can cause differences from TradingView even with exact formulas:

1. **Gold daily warm-up.** Deriv has only 259 closed Gold daily candles (about one year).
   With the correct `ta.highest` behavior, the Gold daily volatility band becomes valid
   at bar index 209, but the 210-ATR window is not full until bar index 278. So for the
   first ~20 trading days after the first run, the Gold daily bands use a partial ATR
   history, and the starting daily trend value comes from that limited history. This can
   make the Gold daily direction differ from a TradingView chart that has years of history.
   The program starts the trend at neutral `0` at the first bar of available data, as the
   Pine script does on a new chart.
   - Bitcoin daily (365 candles) and 4H (both instruments) are fully warmed.
   - After the ATR window fills, new bars use the full window. The stored trend state then
     carries forward, instead of restarting.

2. **Data feed.** Deriv candles and TradingView candles can differ (different feed, gold
   4H candle alignment at Deriv, holidays and market hours). Signals are computed from
   Deriv candles only, so they can differ from a TradingView chart that uses another feed.

### How to complete the numeric parity check

The source check is done. For a numeric check, send a TradingView export of the same
symbol/timeframe (date, time, ZLEMA, ATR, band values, trend, major signals).
Then the values can be compared bar by bar and any difference can be fixed.

Do not change the formulas to make the output look similar. Fix only proven differences.

## 7. Telegram setup

1. Open Telegram, start a chat with **@BotFather**, send `/newbot`, and copy the bot token.
2. Send any message to your new bot (press Start).
3. Get your chat ID:
   - Open `https://api.telegram.org/bot<YOUR_BOT_TOKEN>/getUpdates` in a browser and read `chat.id`, **or**
   - Send a message to **@userinfobot** and read your numeric ID.
4. Put the token and chat ID in GitHub Secrets (next section). Never put them in a file that is committed.

The bot can only send messages to chats that started it. For a group, add the bot to the group and use the group chat ID (negative number).

### Telegram commands

The bot reads commands on the next run (up to 5 minutes), replies in the same chat, and saves each change to `config/config.json`. The workflow commits the file. Only the chat ID in `TELEGRAM_CHAT_ID` can use commands; messages from other chats are ignored and get no reply.

| Command | What it does |
|---|---|
| `/help` (or `/start`) | Shows all commands and all settings: what each one means, allowed values, defaults and current values. |
| `/config` | Shows only the settings in use now. A changed value shows its default next to it, for example `1H (default: 4H)`. |
| `/set <market> <setting> <value>` | Changes one setting. |
| `/enable <market>` / `/disable <market>` | Turns a market on or off. |
| `/reset` | Restores every setting to the default values: both markets on, direction `1D`, entry `4H`, exit `entry` (gold) and `direction` (bitcoin), length `70`, band `1.2`. It does not open or close a trade and does not erase alert history. |

`<market>` is `gold`, `bitcoin`, or `both`. `/set both` changes gold and bitcoin together.

Settings you can change:

| Setting | Allowed values | Default |
|---|---|---|
| `direction` | `1m, 2m, 3m, 5m, 10m, 15m, 20m, 30m, 1H, 2H, 4H, 8H, 1D` | `1D` (Daily) for both markets |
| `entry` | same list as `direction` | `4H` for both markets |
| `exit` | `entry` or `direction` | gold = `entry`, bitcoin = `direction` |
| `length` | whole number from 1 to 500 | `70` for both markets |
| `band` | number greater than 0 | `1.2` for both markets |

Examples:

```text
/set gold entry 1H
/set gold exit direction
/set both length 50
/set bitcoin band 1.5
/disable bitcoin
/reset
```

Fixed settings, shown in `/help` and `/config` but not changed by commands: closed candles only, major trend signals only, no continuation signals, duplicate protection, the 5-minute check interval, the symbol (`AUTO_DISCOVER`) and the alert name. Edit `config/config.json` on GitHub to change those.

A change applies to the same run that reads the command. `/set`, `/enable`, `/disable` and `/reset` change settings only; the saved position and alert history in `state/trading_state.json` stay the same, and the state keeps its existing trend values. If a new `length` is too large for the available candles, the runs fail with an error in the Actions log and a Telegram notice; send `/reset` to return to the default length. Invalid values are rejected with a short reply that starts with `Not saved.`

## 8. GitHub setup

### Repository visibility and Actions minutes

- **Public repository (recommended):** standard GitHub-hosted runners are free. No billing limit for this workflow.
- **Private repository:** the free plan includes 2,000 Actions minutes per month. The worker keeps one job running all month (about 43,200 minutes), which is far more than 2,000 minutes. Use a public repository.
- Secrets work the same in public and private repositories. Secrets are not shown in logs, and the workflow file does not contain any secret values.

### Steps

1. Create a new empty repository on GitHub (no README, no .gitignore).
2. Add these repository secrets: **Settings -> Secrets and variables -> Actions -> New repository secret**
   - `TELEGRAM_BOT_TOKEN` (required)
   - `TELEGRAM_CHAT_ID` (required)
   - `DERIV_APP_ID` (optional; only for the legacy endpoint fallback)
   - `DERIV_WS_URL` (optional; forces one specific Deriv endpoint)
3. Allow the workflow to save state: **Settings -> Actions -> General -> Workflow permissions -> Read and write permissions**.
   (The workflow commits `state/trading_state.json` and `config/config.json` after the run.)
4. Push this project to the repository (commands below).
5. Open the **Actions** tab, choose **Zero Lag Alerts Monitor**, and press **Run workflow**.
   - The first run **initializes** the state: symbols are discovered, trends are recorded, position is `FLAT`, and **no alerts are sent**.
   - From the next closed candle onward, valid major transitions send Telegram alerts.
6. Check the run log. A successful run ends with `No state change.` or a state/config commit.

The workflow file is `.github/workflows/monitor.yml`:

- `workflow_dispatch` (manual run and the worker's successor run) and `schedule: cron "2-59/5 * * * *"` as a fallback.
- The job runs `python -m src.main --worker --duration-minutes 330 --interval-seconds 300`: one monitor pass every 5 minutes inside one job. GitHub's `schedule` event can start runs hours late or drop them (seen on 2026-12-19: only 2 scheduled runs in 8 hours), so the 5-minute timer lives in the job, not in the cron.
- At start, the worker checks that the workflow is active and dispatches the next worker run with `GITHUB_TOKEN` (`workflow_dispatch` always creates a run, also with `GITHUB_TOKEN`). That run waits in the concurrency queue and starts as soon as this job ends. So the chain continues without the GitHub scheduler.
- To stop the bot: disable the workflow (**Actions -> Zero Lag Alerts Monitor -> ... -> Disable workflow**), then cancel the running job. A disabled workflow makes the worker skip the successor dispatch, so the chain ends when the current job stops.
- `concurrency` group `zero-lag-alerts-monitor` with `cancel-in-progress: false`: only one worker runs at a time; one next run waits.
- `timeout-minutes: 350`: safety margin below the 6-hour job limit (the worker stops after 330 minutes).
- `contents: write` permission for the state and config commits, and `actions: write` for the successor dispatch.
- The worker commits `state/trading_state.json` and `config/config.json` after each pass (message ends with `[skip ci]`). The final workflow step saves again if a pass was cut off.
- A failure step sends a short Telegram message if a run fails.

### Windows PowerShell commands

Run these in PowerShell on a PC that has Git and (optionally) the GitHub CLI (`gh`).

```powershell
# 1. Extract the ZIP
Expand-Archive -Path .\zero-lag-alerts.zip -DestinationPath .\zero-lag-alerts

# 2. Go into the project and create the first commit
cd .\zero-lag-alerts
git init
git branch -M main
git add .
git commit -m "Initial commit: Zero Lag major-trend alerts"

# 3. Create an EMPTY repository on GitHub first (no README), then connect it
git remote add origin https://github.com/YOUR_GITHUB_USER/YOUR_REPO.git
git push -u origin main

# 4. Set secrets with the GitHub CLI (or use the GitHub web UI)
gh auth login
gh secret set TELEGRAM_BOT_TOKEN
gh secret set TELEGRAM_CHAT_ID

# 5. (Web UI) Settings -> Actions -> General -> Workflow permissions -> Read and write permissions

# 6. Enable and run the workflow once
gh workflow enable "Zero Lag Alerts Monitor"
gh workflow run "Zero Lag Alerts Monitor"
gh run list --workflow "Zero Lag Alerts Monitor"
```

## 9. State, duplicates and recovery

State is stored in `state/trading_state.json` and committed by the workflow. The workflow never uses Actions cache for state.

For each instrument the state stores:

- `position`: `FLAT`, `LONG` or `SHORT`.
- `trends`: latest confirmed trend per timeframe (direction, entry, exit share these values).
- `last_processed_epoch`: last closed candle processed per timeframe.
- `last_signal`: the last delivered alert.
- `processed_signals`: delivered alert IDs (bounded to the newest 500).
- `pending_alerts`: alerts that Telegram did not accept yet. They are retried on the next run.
- `symbol`, `alert_name`, timestamps.

At the top level, `telegram_update_offset` records the last Telegram message that was read, so each command is handled once.

Behaviour:

- **First run (no state for an instrument):** safe initialization. No historical alerts. Position stays `FLAT`.
- **Normal run:** only candles newer than `last_processed_epoch` are evaluated. A signal is sent only when its candle is the newest closed candle of its timeframe.
- **Missed runs / workflow offline:** all new closed candles are replayed in time order to rebuild the trend and position state. Alerts are sent only for transitions on the newest closed candle of each timeframe. Older missed transitions update state silently (logged as "stale"). You do not get a burst of old alerts.
- **Duplicate protection:** each alert has an ID `instrument:timeframe:candle_epoch:action`. Delivered IDs and pending IDs block a second alert for the same candle and action. Running the same data again sends nothing.
- **Telegram failure:** the alert stays in `pending_alerts`, state is saved, the run exits with an error, and the next run retries the queue in order before new alerts. The workflow failure step also warns you in Telegram.
- **One instrument fails:** the other instrument still runs. State for the failed instrument is not changed. The run exits with an error.
- **Corrupt state file:** the run fails loudly. The file is never silently replaced. Restore the committed file or, to start fresh, reset it to `{"version": 1, "instruments": {}}`.
- **Check interval:** the worker runs a pass every 5 minutes, so an alert can arrive up to about 5 minutes after the candle close, plus run time (about 20-30 seconds). If only the `schedule` fallback starts the job, the delay can be hours.

## 10. Run locally

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt

python -m pytest -q            # automated tests
python -m src.main --dry-run   # real Deriv data, prints alerts, sends nothing, saves nothing
python -m src.main             # real run; needs TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID
python -m src.main --worker --duration-minutes 1   # same as the GitHub job, short test (no dispatch outside GitHub)
```

For a real local run, copy `.env.example` to `.env`, fill in the values, and keep `.env` out of Git (it is already in `.gitignore`).

Exit codes: `0` = run finished with no errors; `1` = error (config, Deriv, Telegram failure, insufficient data, or one instrument failed). Dry run returns `1` only on data/config errors.

## 11. Known limitations

- The formulas match the original AlgoAlpha Pine Script (see section 6), but the output is not yet compared candle by candle with a TradingView chart. **Gold daily is the most affected.**
- Deriv gives about one year of daily history. Gold daily cannot use `length` above about 85. Bitcoin daily above about 120.
- The Gold daily 210-ATR window is full only after about 20 more trading days from the first run (as of 2026-12-19). Until then the Gold daily direction can differ from TradingView.
- Alerts depend on GitHub Actions and Telegram availability. The worker chain covers the GitHub schedule delay, but if the chain breaks (for example after a long GitHub outage, or after the workflow is disabled), only the `schedule` fallback remains and that can be late. You can always press **Run workflow** manually to start a new 5.5-hour worker.
- Signals are computed only when the workflow runs. A candle that closes between two runs is processed on the next run.
- No automatic trading. No stop loss, take profit or position size logic. The system only tracks FLAT / LONG / SHORT and sends alerts.
- Telegram commands are read once per pass, so a reply can take up to 5 minutes. If the bot cannot read Telegram messages, the pass still computes and sends alerts and logs a warning.
- This project does not read TradingView and makes no promise about future prices.
- A Telegram alert is not a guarantee of delivery to your phone if Telegram itself is down; the pending queue resends on the next successful run.
