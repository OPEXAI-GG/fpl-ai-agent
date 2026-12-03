# Configuration and operations

## Runtime configuration

Account credentials and API keys belong in environment settings or GitHub Actions secrets.
Personal team IDs and other non-secret settings belong in environment variables or Actions
variables. Do not commit local databases, tokens, webhook URLs, or personal configuration.

| Setting | Purpose | Default / requirement |
| --- | --- | --- |
| `FPL_ENTRY_ID` | Public manager entry ID | Required for a personalized plan |
| `AGENT_MODE` | `dry` or `live` execution | `dry` |
| `AGENT_ENABLED` | Agent kill switch | `true`; `false` makes a run a no-op |
| `FEATURE_WORKLOAD` | `off`, `shadow`, or `on` | `shadow`, unless valid learning state changes it |
| `ODDS_API_KEY` | Optional bookmaker inputs | Skipped when absent |
| `ANTHROPIC_API_KEY` | Optional bounded scout over FPL's own news text | Skipped when absent |
| `SCOUT_MODEL` | Scout model selection | Repository default |
| `NOTIFY_WEBHOOK` | Optional report and alert destination | Used by explicitly notifying commands/workflows |

The workflows also accept the existing `Discord_webhook` secret as a fallback notification
destination. Discord worker configuration is documented in the [Discord guide](discord-bot.md).

## Execution modes

In dry mode, the agent reads public squad information and reports its recommendation.
It makes no authenticated FPL request. Optional odds and scout services can still use their
own configured keys.

Live execution is implemented but has been tested only against mock servers. It uses a
rotating refresh token, transfer preview/confirmation, lineup submission, and read-back checks.
Enabling it requires an explicit operational decision and these additional settings:

| Setting | Storage | Purpose |
| --- | --- | --- |
| `FPL_REFRESH_TOKEN` | Secret | FPL refresh token |
| `FPL_TOKEN_URL` | Variable | Sign-in endpoint from the manager's browser session |
| `FPL_CLIENT_ID` | Variable | Client ID from the same session |
| `GH_SECRETS_PAT` | Secret | Scoped permission to store the rotated token back in repository secrets |

The scheduled plan reads `AGENT_MODE` from the repository variable. Setting
`AGENT_ENABLED=false` stops the agent. Never include credential values in issue reports.

## GitHub Actions

| Workflow | Trigger | Behavior |
| --- | --- | --- |
| [CI](../.github/workflows/ci.yml) | PRs and master pushes | Lint, formatting, coverage gate, CLI smoke, and Discord tests |
| [Data](../.github/workflows/data.yml) | Daily / weekly and manual | Refresh and publish the football database |
| [Backfill](../.github/workflows/backfill.yml) | Scheduled / manual | Resume historical ingestion |
| [Issue](../.github/workflows/issue.yml) | Every three hours and manual | Observe FPL; issue, commit and later reveal the shared forecast; source health; owner squad alerts |
| [Plan](../.github/workflows/plan.yml) | Every two hours and manual | Deadline-gated planning; publishes reports/database and can notify |
| [Backtest](../.github/workflows/backtest.yml) | Manual | Read-only projection, replay, retro, or explanation workflow; uploads artifacts |
| [Review](../.github/workflows/review.yml) | Tuesday and manual | Review, evaluate, learn, collect lessons, publish, and notify |
| [Canary](../.github/workflows/canary.yml) | Daily and manual | Check live source contracts |
| [Discord reply](../.github/workflows/discord.yml) | Bot / manual | Read-only explanation with an explicit Discord reply |
| [Discord deployment](../.github/workflows/discord-deploy.yml) | Manual | Deploy the worker and register commands |

Check each workflow's declared inputs and permissions before dispatch. A successful local
command is distinct from a successful Actions run. The review workflow has publishing and
notification side effects; validate its stages on isolated data when testing.

The plan's normal action window is 45 minutes to 26 hours before the deadline. Transfers can
wait for team news until five hours before it, subject to price-pressure logic. A manual dry
workflow input keeps the run dry and suppresses publishing/notifications as implemented in
`plan.yml`; inspect its current inputs before use.

## Data lifecycle and reliability

- Local working data lives under ignored `data_cache/`; the database is DuckDB.
- Actions restore and publish parquet exports using the `data` release asset.
- Schema migrations are additive. Keep historical exports and use a copy for experiments.
- Optional source failures are reported; the quality gate controls export readiness.
- A forecast records its cutoff, version, configuration, and eligible comparison runs.
- Finality requires finished and checked FPL event status plus stored points. An older export
  without event status needs a successful data refresh before evaluation or learning can proceed.
- Every export carries a `manifest.json` (rows, columns and SHA-256 per table).
  `fpl-agent verify-export DIR [--complete]` checks it. `data_publish.sh` publishes only a
  complete, verified export: it uploads a dated copy first, confirms it, and only then replaces
  `football-db.tar.zst`. `data_restore.sh` checks the archive's members before unpacking, and
  falls back to the newest dated copy when the rolling asset is missing or older.
  `DATA_ASSET=football-db-<stamp>.tar.zst` restores an earlier database.
- Import verifies the manifest on a private copy and loads in one transaction. Importing the
  same export twice adds nothing. A legacy export without a manifest still loads.
- Automatic repairs and quarantines are off by default. When one is needed, `db-update` stops
  with exit 3 and changes nothing; `--repairs` applies them, journalled.
  `fpl-agent repair-undo [ID]` lists the journal or reverses one repair exactly.
- Each official FPL deadline is stored as it is observed (`fpl_deadlines`, versioned), so a
  later gameweek can show what was known when.
- Learning retains the current state when evidence is missing or insufficient. Use
  `learn --history` and `learn --rollback` for inspection and recovery.

## Forecast issue cycle and public track record

`fpl-agent issue` (run by `issue.yml`, always `AGENT_MODE=dry`) does three things on FPL data
alone, so it keeps working when FotMob or Understat are down:

1. **Observe.** Every run stores a compact row per player in `fpl_observations` (status,
   chance, news, price, ownership, transfers). These are the history that alerts and price
   tracking read.
2. **Issue when due.** The forecast is issued twice per gameweek: a *first* forecast from 30
   hours before the deadline and a *final* one from 6 hours before, never inside 45 minutes.
   A due run refreshes FPL and results first (FPL and football-data only), then issues the
   primary and the calibrated forecast. `--force` issues now.
3. **Commit, then reveal.** Each issued run gets a SHA-256 digest of its canonical rows in
   `forecast_commitments`, published as JSON to the `track-record` release before the deadline.
   After the deadline, `fpl-agent track-record reveal` writes the full forecast; anyone can run
   `track-record verify --file F` to check it hashes to the digest that was published first.
   `scripts/track_record_publish.sh` never replaces an asset that already exists.

The database is published only after a forecast is issued, and never when any core table has
fewer rows than the export it started from (`issue.shrunk_tables`).

| Command | What |
|---|---|
| `issue [--force] [--no-update] [--commit-dir D]` | observe; issue and commit when due |
| `track-record reveal\|verify\|list` | publish past forecasts, check one against its digest |
| `sources [--json]` | freshness of every source; exit 3 when a critical one (FPL) is stale |
| `alerts --entry N [--hours H] [--notify]` | FPL flag and price changes for one squad |

Owner squad alerts in `issue.yml` run only when `FPL_ENTRY_ID` is set, and notify only when the
repository variable `ALERTS_NOTIFY` is `true`.

### What losing FotMob and Understat costs (measured)

`fpl-agent backtest --outage-from DATE` refits the projection with every non-FPL source cut off
from that date. On 2025/26 GW16–30, with an outage from 1 Dec 2025 (400 samples, 11,996 player
rows), MAE was 0.9484 with all sources and 0.9487 without them: a difference of +0.0003 ± 0.0013
points, so no loss was established. This is a historical backtest on one season, not a forward
result; it is the reason the issue cycle runs on FPL data alone and no licensed feed is bought.

See [intelligence.md](intelligence.md) for the detailed evaluation contract and
[architecture.md](architecture.md) for the component map.
