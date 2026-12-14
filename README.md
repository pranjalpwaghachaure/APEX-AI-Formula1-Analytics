# APEX AI — Formula 1 Analytics Platform

A Flask app with six pages, a black/charcoal + racing-red interface, and strict separation of
**LIVE**, **HISTORICAL** and **SIMULATED** data (every page and API response carries its label).

| Page | What it does | Data |
|---|---|---|
| **Race Control** | Leaderboard, session status, track flag, weather, race-control messages | LIVE (needs OpenF1 account) or HISTORICAL |
| **Telemetry Lab** | Speed / throttle / brake / gear charts, two-lap comparison with time delta, CSV | HISTORICAL (OpenF1 `car_data`) |
| **Driver Intelligence** | Explainable driver comparison (pace, peak, consistency, speed-trap, tyre deg) | HISTORICAL, rule-based statistics |
| **Race Replay** | In-browser replay from OpenF1 `location` + launcher for the upstream desktop viewer | HISTORICAL |
| **Simulation Lab** | Configurable Monte-Carlo race sim: grid, styles, weather, safety cars, scoring | SIMULATED |
| **Analytics & History** | Lap-time charts, best/median pace, activity log, CSV exports | HISTORICAL + your history |

## Honesty rules built into the code
- **No fabricated telemetry.** Telemetry/replay come only from OpenF1. If data is missing you get a clear message, not made-up numbers.
- **No fake AI.** *Driver Intelligence* is a transparent statistical comparison (fixed formulas, every factor's contribution shown, confidence from sample size). *Simulation Lab* is a hand-written stochastic model. Neither is a trained ML model and both say so in the UI and API (`model` field).
- Distance in the Telemetry Lab is **derived** by integrating speed (OpenF1 has no distance channel) and is labelled as such.

## Run on macOS (exact steps)

```bash
# 1. Prerequisites (once): Homebrew Python + git
brew install python@3.12 git

# 2. Go to the project folder
cd path/to/apex-ai

# 3. One-command start (creates .venv, installs deps, copies .env, starts server)
bash scripts/start_mac.sh
```
Open **http://127.0.0.1:5000**. Or manually:

```bash
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env          # optional: add OpenF1 credentials
python run.py
```
Run the tests: `source .venv/bin/activate && python -m pytest -q`

### Optional: desktop Race Replay viewer
```bash
bash scripts/setup_replay.sh   # clones IAmTomShaw/f1-race-replay into vendor/ with its own venv
```
Needs Python **3.11–3.13** (PySide6/Arcade wheels) and internet. Then use *Race Replay → Desktop viewer*.

## OpenF1 integration (and the HTTP 403)
Implemented per <https://openf1.org/docs/> and <https://openf1.org/auth.html>:
- Base `https://api.openf1.org/v1/<endpoint>`. **Historical data (2023+) is free, no auth.**
- **Real-time data requires a paid/sponsor account.** Auth: `POST /token` (form `username`, `password`) → bearer token valid **1 hour**; sent as `Authorization: Bearer …`. The client fetches it lazily, refreshes it 1 minute early, and retries once on a 401.
- Filters use raw operators (`date>=…`, `speed>=315`) — built by hand because percent-encoding the operators breaks them.
- "No results" is HTTP 404 → treated as an empty list.
- Rate limits are **not documented**, so the client throttles (`OPENF1_MIN_INTERVAL`, default 0.35 s), honours `Retry-After`, and backs off exponentially on 429/5xx/timeouts. Responses are cached.
- Errors are normalised to `auth | forbidden | rate_limit | bad_request | server | network | not_found` and shown in a banner with a plain-English hint.

**About the 403:** the most likely cause is requesting live/`latest` data without an authenticated sponsor account. APEX now refuses to call live endpoints without credentials and says why, instead of failing. A 403 can also come from a VPN/proxy/firewall. I could not reproduce your original error (your old project wasn't available to me). To find the exact cause on your machine:
```bash
source .venv/bin/activate && python scripts/diagnose_openf1.py
```
It prints status, headers and body for historical vs live requests with and without auth. Also available in-app at `/api/openf1/probe`.

## Project layout
```
run.py                 entry point (binds 127.0.0.1 only)
config.py              .env + settings
apex/openf1.py         OpenF1 client (auth, throttle, retry, cache, error model)
apex/telemetry.py      lap traces, derived distance, lap comparison
apex/insights.py       explainable driver statistics
apex/sim.py            Monte-Carlo race simulator
apex/replay.py         browser replay builder + desktop launcher
apex/store.py          SQLite history (instance/apex.db)
apex/app.py            pages + JSON API + CSV exports
templates/ static/     UI (Chart.js, canvas replay)
scripts/               start_mac.sh, setup_replay.sh, diagnose_openf1.py
tests/                 51 tests (mocked OpenF1)
```

## Security notes
Server binds to localhost. The desktop-viewer launch endpoint accepts only JSON POSTs from loopback, validates year/round, whitelists flags, and never uses a shell. Don't expose this app to a network.

## Known limitations
- Live mode is **untested against the real live feed** (requires a paid OpenF1 account); the code path is covered by mocked tests only.
- OpenF1 `location` is approximate and ~3.7 Hz; the browser replay shows movement, not official timing.
- The desktop viewer is upstream software with its own known leaderboard inaccuracies; first load downloads FastF1 data (slow).
- `car_data`/`location` coverage varies by session; missing data surfaces as a "no data" message.
