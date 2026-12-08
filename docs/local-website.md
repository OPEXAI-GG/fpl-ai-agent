# Matchplan on your own computer

For one manager to use every gameweek before the website is hosted for subscribers. It is the
same read-only site as [the demo](website.md): it reads public FPL data, never signs in to FPL and
never changes a team.

## Windows: one double-click

1. Copy [`scripts/windows/Matchplan.cmd`](../scripts/windows/Matchplan.cmd) to your Desktop.
   `ENTRY` at the top is the team it opens on (empty by default, so it asks at each start); set it with Notepad to skip the question.
2. Double-click it. On the first run it offers to install what is missing (Git and Node.js 22+
   with `winget`, `uv` from astral.sh; each asks Y/N first), downloads the program to
   `%LOCALAPPDATA%\Matchplan\fpl-ai-agent`, then downloads about 200 MB of football data. The
   first start takes roughly 5 to 10 minutes; later starts take about a minute.
3. The browser opens on your team. Keep the black window open while you use the site; close it to
   stop everything.

Disk use is about 4 GB (the database and one published copy of it).

## The plan without the website

`FPL Plan.cmd` (next to `Matchplan.cmd` in `scripts/windows/`) does the data update, then runs
the weekly agent in dry mode and opens `data_cache/plans/gw<N>.md`: the transfers compared across
free-transfer counts, chips, XI, captain and the next weeks. It needs no Node.js and starts no
services; it takes 5 to 15 minutes. On any OS:

```bash
uv run fpl-agent web local --entry <your team ID> --plan-only     # --no-chips for a quicker run
```

**Transfers you already saved this gameweek.** FPL shows them publicly only after the deadline, so
the launcher asks for them first: type every move made this gameweek as `Konsa > Hill, Palmer >
Wirtz` (add the club for a shared name, `Hill (BOU)`), then optionally the free transfers left and
the bank; left empty, both are worked out from the public data and labelled estimated. Press
Enter when there are none. The moves are stored as a correction in `data_cache/team/` and kept for
the rest of the gameweek, so later runs need nothing typed again. Same on any OS:
`--moves "Konsa > Hill, Palmer > Wirtz" --free-transfers 0 --bank 2.7`.

Screen reads and corrections stored with `fpl-agent team` (in `data_cache/team/`) are merged, as in
`fpl-agent plan`.

## Any OS: one command

```bash
uv run fpl-agent web local --entry <your team ID>
```

Options: `--no-refresh` (skip the data check), `--force-refresh` (download again), `--no-browser`,
`--workers N` (default 1), `--port` (API, 8000) and `--site-port` (site, 3000).

## What each start does

1. **Data.** The database lives on your computer and is updated there, from the same public
   sources the weekly CI job used: FPL (prices, availability, fixtures, and the points and match
   stats of every finished gameweek), football-data.co.uk, Understat and FotMob. A source that is
   down is skipped and named in the window; only FPL's own API is required. The first start
   downloads the football history (back to 2017/18) from the `data` release instead of rebuilding
   it; after that the release is used only if it is newer than your database. Offline, the
   database you have is used and the window says so. The update is skipped when the last one was
   under 3 hours ago.
2. **Revision.** A new read-only revision is published (with FPL's live bootstrap, fixtures and
   the top-10k ownership sample) when the data changed, when there is none, or when the deadline
   it was captured for has passed. Older revisions are deleted.
3. **Site.** `npm ci` and `next build` run only when the lockfile or site source changed.
4. **Start.** The API, one worker and the site start on `127.0.0.1` only. Your team's plan is
   queued straight away, so the Plan tab is usually filled in by the time you open it. A plan
   may run for up to 40 minutes on a single machine (`WEB_PLAN_BUDGET_S=2400`); the preliminary
   answer for your most likely free-transfer count arrives in about two minutes.

A second double-click while it is running just opens the browser.

## Weekly routine

Start Matchplan after the gameweek's last match (Tuesday's full data refresh is best) and again on
deadline day for the latest prices and availability. Read the plan for **your** free-transfer
count in the table: the public data can't see your exact count or transfers you made since the
last deadline, so plan before you make this week's moves. Make any changes yourself on the FPL
site.

## Limits

- The data is as fresh as your last start (updated if more than 3 hours old). FPL's availability
  flags are the only team news in it.
- **FotMob and Understat are not answering** (since November 2026: FotMob's API returns 401, also
  from a home connection, and Understat shows a maintenance page). For Premier League matches they
  do not have, the model uses FPL's own per-match xG, xA and defensive counts, which agree closely
  with FotMob's where both exist. Players' matches in other leagues and cups stop updating until
  FotMob answers again.
- One computer, one person: the store is SQLite and the workers are local processes.
- Until the pull request is merged the launcher follows its branch; after the merge it falls back
  to `master` automatically.
