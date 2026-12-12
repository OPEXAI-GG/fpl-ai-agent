# Documentation

## Start here

- [Project overview and installation](../README.md)
- [Your first team plan and CLI reference](usage.md)
- [Current team and transfer comparison](current-team.md): screenshots, corrections, statuses.
- [Configuration and operations](operations.md)
- [Discord interface](discord-bot.md)
- [Website demo](website.md): launch, architecture, timings, and model-improvement status.

## Understand the engine

- [Architecture](architecture.md): data, models, simulation, planning, and execution.
- [Evaluation and learning](intelligence.md): cutoffs, shadow features, calibration, and rollback.
- [football-docs](football-docs.md): third-party FPL API field reference that our contracts are
  tested against, and provider docs for coding agents.
- [2026/27 rules](../rules/2026_27.yaml): scoring and game rules as versioned data.

## Check the evidence

- [Runtime verification — 4 November 2026](validation-2026-11-04.md): dataset hash, model
  results, workflow runs, and remaining limitations. This is a dated record, not a live status page.
- [Database rebuild and backtests — 8 December 2026](validation-2026-12-08.md): sources used,
  what football-docs changed, 38 gameweek backtests of the old, refreshed and clean databases.
- [CI](https://github.com/OPEXAI-GG/fpl-ai-agent/actions/workflows/ci.yml): current automated checks.

## Build with us

- [Contributing](../CONTRIBUTING.md)
- [Product roadmap](../ROADMAP.md)

Seasons use their start year: `2026` means 2026/27. Store money in tenths of a million
pounds internally; times used for forecast cutoffs are UTC.
