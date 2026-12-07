# Third-party notices

This project depends on software and data that other people publish. Their licenses and terms
apply to those parts, not the [LICENSE](LICENSE) of this repository.

## Data sources

| Source | Used for | Terms |
| --- | --- | --- |
| [Fantasy Premier League API](https://fantasy.premierleague.com) | Players, prices, fixtures, points, public squads | Unofficial use of public endpoints. Not affiliated with or endorsed by the Premier League. |
| [vaastav/Fantasy-Premier-League](https://github.com/vaastav/Fantasy-Premier-League) | Historical FPL gameweek data | MIT License, Copyright (c) 2017-19 Vaastav Anand |
| [football-data.co.uk](https://www.football-data.co.uk) | Historical results, odds, and expected goals where published | Free data; credit to football-data.co.uk is requested |
| [FotMob](https://www.fotmob.com) | Match statistics and appearances, when reachable | Subject to FotMob's terms of use |
| [Understat](https://understat.com) | Shot-level expected goals, when reachable | Subject to Understat's terms of use |
| [The Odds API](https://the-odds-api.com) | Bookmaker odds, with your own API key | Subject to The Odds API's terms |

The engine runs on FPL data alone when the optional sources are unavailable.

## Vendored agent skills (`.claude/skills/`)

Development aids for coding assistants, recorded in `skills-lock.json`. They are not part of the
application.

| Skill | Source | License |
| --- | --- | --- |
| frontend-design, webapp-testing | [anthropics/skills](https://github.com/anthropics/skills) | Apache License 2.0 (`LICENSE.txt` in each folder) |
| vercel-react-best-practices, web-design-guidelines | [vercel-labs/agent-skills](https://github.com/vercel-labs/agent-skills) | MIT |
| find-skills | [vercel-labs/skills](https://github.com/vercel-labs/skills) | MIT, Copyright (c) 2026 Vercel, Inc. |

## Libraries

Python, Node.js, and front-end dependencies are declared in `pyproject.toml`,
`web/package.json`, and `discord/package.json`, with exact versions in `uv.lock` and the
`package-lock.json` files. Each package is distributed under its own license.
