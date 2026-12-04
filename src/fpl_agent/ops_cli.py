"""Command-line entry points for the operations commands: the issue-and-record cycle, the public
track record, squad alerts and the source health view. Kept apart from `cli.py`, which holds the
planning commands; `cli.main` hands these commands over unchanged."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

COMMANDS = ("issue", "track-record", "alerts", "sources")


def add_parsers(sub) -> None:
    i = sub.add_parser("issue", help="observe FPL; issue and commit the shared forecast when due")
    i.add_argument("--db", default="data_cache/football.duckdb")
    i.add_argument("--import-dir", default=None, help="load a previous export first")
    i.add_argument("--export", default=None, help="write the database as parquet here")
    i.add_argument("--season", default="2026")
    i.add_argument("--horizon", type=int, default=8)
    i.add_argument("--samples", type=int, default=1000)
    i.add_argument("--force", action="store_true", help="issue now, whatever the window says")
    i.add_argument("--no-update", action="store_true", help="do not refresh from FPL first")
    i.add_argument("--commit-dir", default=None, help="write each commitment as JSON here")
    i.add_argument("--github-output", default=os.environ.get("GITHUB_OUTPUT"),
                   help="append status=... and issued=... for a workflow")  # fmt: skip

    t = sub.add_parser("track-record", help="reveal or verify committed forecasts")
    t.add_argument("action", choices=["reveal", "verify", "list"])
    t.add_argument("--db", default="data_cache/football.duckdb")
    t.add_argument("--import-dir", default=None)
    t.add_argument("--season", default="2026")
    t.add_argument("--gw", type=int, default=0, help="reveal: this gameweek (0 = all past)")
    t.add_argument("--out", default="data_cache/track-record", help="reveal: write files here")
    t.add_argument("--file", default=None, help="verify: a revealed forecast JSON file")

    a = sub.add_parser("alerts", help="squad alerts from FPL's own flags since the last plan")
    a.add_argument("--db", default="data_cache/football.duckdb")
    a.add_argument("--import-dir", default=None)
    a.add_argument("--season", default="2026")
    a.add_argument("--entry", type=int, default=None, help="FPL team id (or FPL_ENTRY_ID)")
    a.add_argument("--hours", type=float, default=6.0, help="look back this far for changes")
    a.add_argument("--notify", action="store_true", help="send to NOTIFY_WEBHOOK when any")

    s = sub.add_parser("sources", help="freshness and status of every data source")
    s.add_argument("--db", default="data_cache/football.duckdb")
    s.add_argument("--import-dir", default=None)
    s.add_argument("--json", action="store_true")


def _db(args):
    from fpl_agent.db.database import FootballDB

    db = FootballDB(args.db)
    if getattr(args, "import_dir", None):
        db.import_parquet(args.import_dir)
    return db


def run(args) -> int:
    return {"issue": issue_cmd, "track-record": track_record_cmd, "alerts": alerts_cmd,
            "sources": sources_cmd}[args.cmd](args)  # fmt: skip


def issue_cmd(args) -> int:
    from fpl_agent import issue

    db = _db(args)
    res = issue.run(db, int(args.season), update=not args.no_update, force=args.force,
                    horizon=args.horizon, samples=args.samples)  # fmt: skip
    print(res.summary())
    if args.commit_dir and res.commitments:
        for p in issue.write_commitments(res, Path(args.commit_dir)):
            print(f"commitment written: {p}")
    code = 0
    if args.export and res.status != "error":
        db.export_parquet(args.export)
        if args.import_dir:
            shrunk = issue.shrunk_tables(Path(args.import_dir), Path(args.export))
            if shrunk:
                print("NOT SAFE TO PUBLISH, tables shrank: " + "; ".join(shrunk))
                code = 3
    if res.status == "error":
        code = 1 if res.observed == 0 else 2
    if args.github_output:
        with open(args.github_output, "a", encoding="utf-8") as f:
            f.write(f"status={res.status}\nissued={'true' if res.run_id else 'false'}\n"
                    f"publish={'true' if code == 0 else 'false'}\n")  # fmt: skip
    db.close()
    return code


def track_record_cmd(args) -> int:
    from fpl_agent import issue, pit

    if args.action == "verify":
        if not args.file:
            print("verify needs --file")
            return 2
        data = json.loads(Path(args.file).read_text(encoding="utf-8"))
        ok = issue.verify(data["rows"], data["digest"])
        print(f"{'MATCHES' if ok else 'DOES NOT MATCH'} commitment {data['digest']}")
        return 0 if ok else 1
    db = _db(args)
    season = int(args.season)
    rows = db.query(
        "SELECT run_id, gw, deadline, digest, committed_at, eligible FROM forecast_commitments "
        "WHERE season = ? ORDER BY gw, committed_at", [season])  # fmt: skip
    if args.action == "list":
        for r in rows.itertuples():
            print(f"GW{r.gw} {r.run_id} {r.digest} committed {r.committed_at} "
                  f"deadline {r.deadline} eligible={r.eligible}")  # fmt: skip
        return 0
    now = pit.utc(pit.now())
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    n = 0
    for r in rows.itertuples():
        if args.gw and r.gw != args.gw:
            continue
        if r.deadline is None or pit.utc(r.deadline) > now:
            continue  # a forecast is only revealed after its deadline
        p = out / f"forecast-{season}-gw{int(r.gw):02d}-{r.run_id}.json"
        p.write_text(json.dumps(issue.reveal(db, r.run_id), default=str), encoding="utf-8")
        n += 1
    print(f"revealed {n} forecast(s) into {out}")
    return 0


def alerts_cmd(args) -> int:
    from fpl_agent import alerts, notify
    from fpl_agent.config import Settings

    entry = args.entry or Settings.from_env().entry_id
    if entry is None:
        print("alerts need --entry or FPL_ENTRY_ID")
        return 2
    db = _db(args)
    found = alerts.for_entry(db, int(args.season), int(entry), hours=args.hours)
    text = alerts.format_alerts(found, alerts.names(db, int(args.season)))
    print(text)
    if args.notify and found:
        notify.send(text)
    return 0


def sources_cmd(args) -> int:
    from fpl_agent import sources

    db = _db(args)
    rows = sources.health(db)
    if args.json:
        print(json.dumps(rows, indent=2, default=str))
    else:
        sys.stdout.write(sources.format_health(rows) + "\n")
    return 0 if all(r["state"] != "stale" or not r["critical"] for r in rows) else 3
