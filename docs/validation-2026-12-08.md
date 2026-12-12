# Database rebuild and backtests, 8 December 2026

Request: rebuild the database "with the new integrated football data" (football-docs, PR #67) and
complete at least 10 backtests before any official dry run. All numbers below are **backtests**
on finished gameweeks, not forward results.

## What football-docs changed, and what it did not

football-docs is documentation about data providers. It adds **no rows** to the database. Its
pinned FPL field observations (30 Nov 2026, GW12) are now used during every data update: the live
bootstrap, fixtures and event-live responses are compared with them and the result is stored as a
`football-docs:<endpoint>` step in `source_attempts`. On 8 Dec the live API matched the
observations: no observed field was missing or retyped. The only difference was a new
`contests[]` list in bootstrap-static, which we do not read.

## Sources on 8 December

| Source | State | Used |
| --- | --- | --- |
| FPL API | 200 | yes: players, fixtures, GW14 points |
| football-data.co.uk | 200 | yes: E0, E1, E2 results and odds |
| vaastav archive (GitHub) | 200 | yes: the clean rebuild only |
| FotMob | 401 on `/api/data/leagues` | no |
| Understat | "We will come back soon" page | no |

## Databases compared

| Name | How it was built |
| --- | --- |
| old | `data` release export of 2026-12-08 11:17 UTC (production) |
| refreshed | old + a full `db-update` (points, E0-E2, every Understat and FotMob source tried) |
| clean | empty database: `backfill` 2017-2026, then `db-update --repairs` (the price quarantine) |
| relabelled | refreshed with 222 historical Premier League matches given FPL's gameweek (scratch copy) |
| nodetail | refreshed, backtested as if FotMob and Understat had never existed (`outage_from` 2016-01-01) |

The refreshed database passed every quality check with no issues. Against old it adds GW14 points
(679 rows), a new squad snapshot, one football-data result, 640 odds rows, 320 team-match rows
and two new players; nothing else changed.

The clean rebuild cannot replace production: FotMob player stats (24.4 M rows), shots and
Understat xG cannot be fetched again, and the point-in-time squad snapshots of 2026/27 (prices,
status, news at each deadline) exist only in the archive. It did reproduce FPL's points exactly
(239,478 rows, the same as refreshed), and it found the bug below.

## Bug found by the clean rebuild: no gameweeks for past seasons

`assign_gameweeks` was written in October but never called. Past Premier League matches had their
gameweek only because FotMob supplied a league round. Without FotMob, every football-data match of
2017-2025 had no gameweek, so the backtest silently found no fixtures and skipped those seasons.
The data update and backfill now fill empty labels from FPL's own kickoffs (by exact kickoff, or
by home club and date for football-data rows). In the clean rebuild this labels every match of
2023-2025 with no disagreement against FPL; 2020-2022 have 8-11 unlabelled matches each, and
2017-2019 none, because the archive has no club for those squad rows.

It also showed that the FotMob round is not always FPL's gameweek: 222 matches in the production
database carry a league round for a rearranged fixture (5 in 2025/26, 93 in 2019/20). The quality
checks now report this as a warning. Existing labels are not changed automatically, because that is
a repair and repairs are opt-in (a blocked repair would stop the 3-hourly issue cycle).

## Backtests

`projection_backtest`: for each gameweek the model sees only data from before that gameweek's
deadline, refits the minutes model every 6 gameweeks, and is scored on official points. 1,000
samples, seed 0. Pairs are scored on identical player-gameweeks (season, gameweek, FPL id). The
uncertainty is a standard error over per-gameweek mean differences.

**38 gameweek cutoffs**: 2025/26 GW8-37 (30) and 2026/27 GW6-12 and 14 (8). 2026/27 GW4, 5 and
13 have no stored squad snapshot, so they cannot be backtested; the old database has no GW14 points.

### 2025/26, GW8-37, 23,424 player-gameweeks in every pair

| vs old | MAE | RMSE | bias | MAE diff (SE) | squared-error diff (SE) | weeks better / worse |
| --- | --- | --- | --- | --- | --- | --- |
| old | 0.9373 | 1.9263 | -0.074 | | | |
| refreshed | 0.9367 | 1.9256 | -0.074 | -0.0006 (0.0004) | -0.0025 (0.0021) | 16 / 14 |
| relabelled | 0.9343 | 1.9094 | -0.055 | -0.0028 (0.0027) | -0.061 (0.042) | 16 / 14 |
| nodetail | 0.9308 | 1.9354 | -0.102 | -0.0065 (0.0009) | +0.036 (0.006) | 28 / 2 |
| clean | 0.9267 | 1.9185 | -0.086 | -0.0104 (0.0029) | -0.026 (0.043) | 27 / 3 |

Seed check: clean with seed 1 against seed 0, -0.0001 (0.0007) MAE. On the same rows FPL's own xP
scored MAE 1.1148 and the last-five-fixtures average 1.0414 (23,338 rows).

### 2026/27, GW6-12, 4,687 player-gameweeks

| | MAE | RMSE | bias |
| --- | --- | --- | --- |
| old | 1.0499 | 2.0177 | -0.100 |
| refreshed | 1.0491 | 2.0162 | -0.100 |

MAE difference -0.0008 (0.0009). The refreshed database also scores GW14: 677 more rows.

### Reading

- **Refreshed = old.** Same accuracy on both seasons. It is the database to use: it keeps the
  archive and adds GW14.
- **Dropping the FotMob/Understat archive is not an improvement**, although MAE falls: the model
  under-predicts more (bias -0.102) and squared error rises by 5.6 SE. Expected points drive
  decisions, so the mean matters more than the median here.
- **FPL's gameweek labels help**, but not conclusively: the 149 player-gameweeks whose forecast
  moved by more than a point went from 3.57 to 3.13 MAE, overall squared error fell by 1.5 SE.
  Correcting the 222 labels is a reviewed, opt-in repair for later.
- The clean rebuild's better MAE comes from the same two effects (no archive, FPL labels); its
  squared-error change is not established (0.6 SE).

Decision quality (`replay`, `retro`) was not part of this run; these are forecast-accuracy
backtests only.

## Not done

- The rebuilt database was not published to the `data` release, and no dry run was started.
