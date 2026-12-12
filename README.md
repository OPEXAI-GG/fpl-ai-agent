# FPL AI Agent

[![CI](https://github.com/OPEXAI-GG/fpl-ai-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/OPEXAI-GG/fpl-ai-agent/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)

**Football forecasts, personalized team planning, and a weekly learning loop for Fantasy Premier League.**

FPL AI Agent combines a football database, player-level match simulations, and a constrained
planner to recommend transfers, chips, a starting XI, and captaincy. The aim is to help managers
make informed decisions and improve their teams and ranks.

The current product is a CLI with GitHub Actions automation and an optional Discord interface.
A customer-facing website and subscriptions are planned; see the [roadmap](ROADMAP.md).

**Dry by default:** the agent reports its recommendations without signing in to FPL or changing
your team. Live execution is implemented but has only been tested against mock servers.

[Documentation](docs/README.md) · [Usage](docs/usage.md) · [Architecture](docs/architecture.md) · [Contributing](CONTRIBUTING.md)

## What it does

- **Builds a football database:** FPL snapshots and points, fixtures, appearances, xG, shots,
  odds, and cross-source player and club identities.
- **Forecasts distributions:** minutes, goals, assists, clean sheets, saves, defensive
  contributions, cards, and bonus combine into expected points, risk, and upside.
- **Plans for your squad:** budget, selling prices, free transfers, club limits, and available
  chips constrain an eight-gameweek horizon by default (`--horizon` is configurable).
- **Explains and reviews decisions:** stores forecasts and plans, reviews finalized outcomes,
  and records bounded calibration and learning updates.
- **Keeps a verifiable track record:** each issued forecast is committed by hash before the
  deadline and revealed after it, so anyone can check it was not edited
  ([operations](docs/operations.md#forecast-issue-cycle-and-public-track-record)).
- **Automates the routine:** data refresh, planning, backtests, and weekly reviews have existing
  GitHub Actions workflows. Discord provides an optional command interface.

## Current status

| Area | Status |
| --- | --- |
| Database, simulation, and team planning | Implemented; covered by offline tests and recorded data |
| Weekly evaluation and learning | Implemented with finality checks, matched comparisons, and rollback |
| Workload feature | Shadow by default; historical validation has not established an accuracy gain |
| Live FPL execution | Implemented; real-account behavior remains unverified |
| Forecast issue cycle and track record | Implemented; runs on FPL data alone, dry mode |
| Website | Read-only demo: plan, check a move, squad alerts, mini-league mode |
| Accounts and subscriptions | Planned |

## What the evidence shows so far

Football is noisy and one season is a small sample. Each result below says what kind of evidence
it is.

| Claim | Kind of evidence | Result |
| --- | --- | --- |
| Points forecasts after the simulator repairs | Historical backtest, 2025/26 GW16–30, 11,996 identical player rows | MAE 0.948 → 0.926; RMSE unchanged (1.876 → 1.875); forecasts sit slightly below actual points |
| Simulator against simple baselines | Historical backtest on common rows | Better at every position |
| FPL data alone, without FotMob or Understat | Historical ablation, 2025/26 | No measurable loss (+0.0003 ± 0.0013 MAE) |
| Workload (fixture congestion) feature | Historical walk-forward, 2025/26 | No established gain; stays in shadow |
| Forecasts made before each deadline | Forward, hash-committed [track record](https://github.com/OPEXAI-GG/fpl-ai-agent/releases/tag/track-record) | Started in GW14 of 2026/27; too few gameweeks to judge yet |
| Better FPL rank for a manager who follows the plans | Not established | An objective, not a demonstrated outcome |

Details, cutoffs, and limitations are in [evaluation and learning](docs/intelligence.md) and the
[runtime verification report](docs/validation-2026-11-04.md).

## Quick start

Requirements: Python 3.12+ (3.13 recommended), [uv](https://docs.astral.sh/uv/), and Git.
Node.js 22+ is needed only for the Discord component.

```bash
uv sync --frozen
uv run --frozen fpl-agent --help
uv run --frozen fpl-agent status
```

The offline test suite needs no FPL account or API keys:

```bash
uv run --frozen pytest -q
```

For a team recommendation, first prepare the database and supply your public FPL entry ID.
Follow the [first-plan guide](docs/usage.md#your-first-team-plan).

## Documentation

| Guide | Contents |
| --- | --- |
| [Usage](docs/usage.md) | Prepare data, request a team plan, backfill history, and use the CLI |
| [Operations](docs/operations.md) | Configuration, workflows, data storage, and execution modes |
| [Architecture](docs/architecture.md) | Database, statistical models, simulation, planner, and rails |
| [Evaluation and learning](docs/intelligence.md) | Cutoffs, workload features, promotion, and rollback |
| [Runtime verification](docs/validation-2026-11-04.md) | Dataset identity, observed results, and workflow evidence |
| [Discord](docs/discord-bot.md) | Commands, setup, and deployment configuration |
| [Website demo](docs/website.md) | Read-only site from a team ID: launch, architecture, and limits |
| [Run it on your own PC](docs/local-website.md) | One command, or a Windows double-click launcher |
| [Accounts and billing](docs/accounts-and-billing.md) | Sign-in and Stripe design (not built yet) |
| [football-docs](docs/football-docs.md) | Third-party FPL API field reference and provider docs for coding agents |
| [Contributing](CONTRIBUTING.md) | Development workflow, validation, and review expectations |
| [Roadmap](ROADMAP.md) | Direction toward a customer-facing subscription product |

## Repository structure

```text
src/fpl_agent/       Application and CLI
  data/             Source clients and public squad state
  db/               Schema, ingestion, identity resolution, and quality checks
  model/            Strength, minutes, player rates, simulation, and projections
  solver/           Transfers, chips, lineup, and captaincy
  execution/        Safety checks and dry/live execution
rules/              Versioned FPL season rules
tests/             Offline, contract, property, workflow, and end-to-end tests
discord/           Discord worker and its tests
scripts/           Data restore/publish and fixture utilities
third_party/       Pinned third-party reference files, with licences and provenance
docs/              User, developer, and validation guides
.github/           CI, automation, and contribution templates
```

## Data sources

The engine reads the public Fantasy Premier League API, historical FPL data from
[vaastav/Fantasy-Premier-League](https://github.com/vaastav/Fantasy-Premier-League),
results and odds from [football-data.co.uk](https://www.football-data.co.uk), and, when they are
reachable, FotMob, Understat, and The Odds API (with your own key). Each source keeps its own
terms; see [third-party notices](THIRD_PARTY_NOTICES.md).

This project is not affiliated with or endorsed by the Premier League or Fantasy Premier League.
Its output is information, not a guarantee of points or rank.

## Acknowledgements

The FPL API field reference in `third_party/football-docs/` and the provider docs in `.mcp.json`
come from [football-docs](https://github.com/withqwerty/football-docs) by withqwerty and
contributors, under the MIT License. See [docs/football-docs.md](docs/football-docs.md).

## Development

See [CONTRIBUTING.md](CONTRIBUTING.md) for the required checks and model-change evidence.
Report reproducible problems with the [bug form](https://github.com/OPEXAI-GG/fpl-ai-agent/issues/new?template=bug_report.yml)
or propose a user outcome with the [feature form](https://github.com/OPEXAI-GG/fpl-ai-agent/issues/new?template=feature_request.yml).

## Security and license

Report vulnerabilities privately as described in [SECURITY.md](SECURITY.md). See
[LICENSE](LICENSE) for the terms that apply to this code.
