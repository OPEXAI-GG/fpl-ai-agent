# football-docs

[football-docs](https://github.com/withqwerty/football-docs) (MIT, by withqwerty and
contributors) is a searchable index of documentation for about 40 football data providers and
tools, served to coding agents as an MCP server. It is reference material about data sources, not
match data: nothing from it enters the football database or the model.

This project uses it in two ways.

## 1. A second witness for the FPL API's shape

FPL publishes no schema. Our contracts (`src/fpl_agent/contracts.py`) and typed models
(`src/fpl_agent/data/schemas.py`) are tested against responses we recorded ourselves. football-docs
publishes its own dated observations of every public FPL endpoint: field names and JSON types, with
no player, manager or league values.

A pinned copy lives in `third_party/football-docs/`:

| File | What it is |
| --- | --- |
| `fpl-observations.json` | Unmodified copy of upstream `data/fpl-observations.json` (observed 2026-11-30, GW12) |
| `PROVENANCE.json` | Upstream commit SHA, retrieval date, licence, and the file's SHA-256 |
| `LICENSE` | MIT terms and attribution |

`tests/test_football_docs.py` checks, against that copy:

- the contracts accept a response built only from the observed fields, and the typed models accept
  it with the observed types, including where FPL sends `null`;
- every raw field our code reads (deadline observation, ingestion, current-team import, mini-league
  strategy, the FPL per-match stats the model falls back on) was observed;
- our recorded test fixture has no field that FPL has since dropped;
- the copy matches its recorded SHA-256, so it cannot be edited by accident.

`src/fpl_agent/data/football_docs.py` loads and verifies the copy. Every data update
(`fpl-agent db-update`, and the update inside `fpl-agent issue`) also compares the live
bootstrap, fixtures and first event-live response with it and records the result as a
`football-docs:<endpoint>` step in `source_attempts`. That step is informational: an observed field
FPL has since dropped or retyped is written as a note, not a failure or an alert, because the
contracts already stop a run when a field we read is missing. Notes mean the copy is due a refresh.
The daily canary still checks the live API with the same contracts.

### Updating the copy

```bash
uv run python scripts/update_football_docs.py <40-char commit SHA>          # print field changes
uv run python scripts/update_football_docs.py <40-char commit SHA> --write  # replace the copy
uv run pytest tests/test_football_docs.py
```

Read the printed list of added, removed and retyped fields before writing. A removed or retyped
field that we read will fail the tests: fix the parser, not the test. Check that upstream is still
MIT before accepting a new commit.

## 2. Provider docs for coding agents

`.mcp.json` registers the football-docs MCP server (pinned to 0.17.12) for Claude Code in this
repository, so an agent working here can look up FPL endpoints, football-data.co.uk column keys,
FotMob and Understat notes, and the libraries we might adopt, instead of guessing. It needs
Node.js 22.13 or newer and runs locally with no API key. Claude Code asks before enabling a
project MCP server.

For Codex:

```bash
codex mcp add football-docs -- npx -y football-docs@0.17.12
```

Treat its answers as documentation with a date, not as a guarantee: FPL and the free sources change
without notice, and the canary remains the check of what they return today.
