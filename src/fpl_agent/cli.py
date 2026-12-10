"""Command line entry point: `fpl-agent snapshot`."""

from __future__ import annotations

import argparse
import json
import os
import sys

from fpl_agent.config import Settings
from fpl_agent.data.calendar import next_event
from fpl_agent.data.fpl_client import FPLClient
from fpl_agent.data.id_map import build_id_map, coverage
from fpl_agent.data.players import fixtures_frame, players_frame
from fpl_agent.data.schemas import Bootstrap
from fpl_agent.data.store import SnapshotStore
from fpl_agent.data.understat import UnderstatClient, player_frames


def snapshot(settings: Settings) -> int:
    client = FPLClient()
    raw = client.bootstrap_raw()
    fixtures = client.fixtures_raw()
    bs = Bootstrap.model_validate(raw)
    nxt = next_event(bs)
    gw = nxt.id if nxt else None
    store = SnapshotStore(settings.snapshot_dir)
    store.write("bootstrap", gw, raw)
    store.write("fixtures", gw, fixtures)
    store.write_frame("players", players_frame(raw), gw)
    store.write_frame("fixtures", fixtures_frame(fixtures), gw)
    print(f"snapshot saved for GW{gw}: {len(bs.elements)} players, {len(fixtures)} fixtures")
    return 0


def understat(settings: Settings, season: str, with_players: bool, limit: int | None) -> int:

    import pandas as pd

    fpl_raw = FPLClient().bootstrap_raw()
    nxt = next_event(Bootstrap.model_validate(fpl_raw))
    gw = nxt.id if nxt else None
    store = SnapshotStore(settings.snapshot_dir)
    client = UnderstatClient()
    league = client.league_data(season)
    store.write("understat_league", gw, league)
    id_map = build_id_map(fpl_raw, league["players"])
    store.write_frame("id_map", id_map, gw)
    cov = coverage(id_map, fpl_raw)
    print(json.dumps({k: v for k, v in cov.items() if k != "missing"}))
    if cov["missing"]:
        print("unmapped players with minutes:", ", ".join(cov["missing"]))
    if with_players:
        ids = id_map.dropna(subset=["fpl_id"])["understat_id"].tolist()[:limit]
        matches, shots = [], []
        for uid in ids:
            m, s = player_frames(client.player_data(uid))
            matches.append(m)
            shots.append(s)
        store.write_frame("understat_matches", pd.concat(matches, ignore_index=True), gw)
        store.write_frame("understat_shots", pd.concat(shots, ignore_index=True), gw)
        print(f"stored match + shot history for {len(ids)} players")
    return 0


def db_update(args: argparse.Namespace) -> int:
    from pathlib import Path

    from fpl_agent.data import leagues
    from fpl_agent.db.database import FootballDB
    from fpl_agent.pipeline import UpdateOptions, run_update

    fotmob = (
        tuple(leagues.LEAGUES)
        if args.fotmob == "all"
        else tuple(c for c in (args.fotmob or "").split(",") if c)
    )
    opts = UpdateOptions(
        season=int(args.season),
        fotmob=fotmob,
        fotmob_matches=args.fotmob_matches,
        understat_leagues=tuple(c for c in args.understat_leagues.split(",") if c),
        football_data=tuple(d for d in (args.football_data or "").split(",") if d),
        points=args.points,
        players=args.players,
        player_limit=args.limit,
        export=Path(args.export) if args.export else None,
        repairs=args.repairs,
    )
    db = FootballDB(args.db)
    if args.import_dir:
        db.import_parquet(args.import_dir)
    result = run_update(db, opts)
    print(result.message())
    return result.exit_code


def backfill(args: argparse.Namespace) -> int:
    from pathlib import Path

    from fpl_agent.data import leagues
    from fpl_agent.db.database import FootballDB
    from fpl_agent.pipeline import BackfillOptions, run_backfill

    comps = tuple(c for c in args.competitions.split(",") if c) or tuple(leagues.LEAGUES)
    opts = BackfillOptions(
        start=args.start,
        end=args.end,
        competitions=comps,
        fotmob_matches=args.fotmob_matches,
        sources=tuple(s for s in args.sources.split(",") if s),
        export=Path(args.export) if args.export else None,
        max_minutes=args.max_minutes,
        repairs=args.repairs,
    )
    db = FootballDB(args.db)
    if args.import_dir:
        db.import_parquet(args.import_dir)
    result = run_backfill(db, opts)
    print(result.message())
    return result.exit_code


def _open_db(args: argparse.Namespace):
    from fpl_agent.db.database import FootballDB

    db = FootballDB(args.db)
    if getattr(args, "import_dir", None):
        db.import_parquet(args.import_dir)
    return db


def status(settings: Settings) -> int:
    """What the agent will do on its next run, and which settings are missing (never values)."""
    import os

    live = ["FPL_REFRESH_TOKEN", "FPL_TOKEN_URL", "FPL_CLIENT_ID", "FPL_ENTRY_ID"]
    missing = [k for k in live if not os.environ.get(k)]
    if not settings.enabled:
        print("Kill switch is ON (AGENT_ENABLED=false): the agent will do nothing.")
    elif settings.is_live:
        print("Mode: LIVE - the agent will make moves on your FPL team and then report them.")
        if missing:
            print("Cannot act yet; missing: " + ", ".join(missing) + ". Runs will stop.")
            return 2
    else:
        print("Mode: DRY - the agent only reports; it never logs in to FPL or changes your team.")
    for k in ("ANTHROPIC_API_KEY", "ODDS_API_KEY", "NOTIFY_WEBHOOK"):
        print(f"{k}: {'set' if os.environ.get(k) else 'not set'}")
    from fpl_agent.model import overlays

    print(
        "features: "
        + ", ".join(f"{k}={v}" for k, v in overlays.modes().items())
        + " (env only; `features --db` adds the learning state)"
    )
    return 0


def token_check(settings: Settings, notify_on_fail: bool = True) -> int:
    """Sign in to FPL once and read the team: keeps the rotating token in use (it lapses when
    unused for hours) and warns on Discord while there is still time to paste a fresh one."""
    from fpl_agent import notify
    from fpl_agent.execution.auth import AuthError, TokenExchange
    from fpl_agent.execution.fpl_writer import FPLWriter

    if not settings.is_live or settings.entry_id is None:
        print("token check skipped: not in live mode or no FPL_ENTRY_ID")
        return 0
    try:
        tokens = TokenExchange.from_env().exchange()
        FPLWriter(tokens.access, settings.entry_id).my_team()
    except AuthError as exc:
        why = str(exc)
    except Exception as exc:  # noqa: BLE001  (a failed read is a failed check)
        why = f"FPL sign-in worked but your team could not be read ({type(exc).__name__})"
    else:
        print("FPL sign-in OK: token rotated and saved")
        return 0
    msg = ("FPL token check failed: " + why + ". Paste a fresh refresh token into the "
           "FPL_REFRESH_TOKEN secret before the next deadline, then keep FPL closed in the "
           "browser until the next run.")  # fmt: skip
    print(msg)
    if notify_on_fail:
        notify.send(msg)
    return 2


def gw_summary_cmd(args: argparse.Namespace, settings: Settings) -> int:
    """How your team did in the latest finished gameweek; sent to Discord with --notify."""
    from fpl_agent import notify
    from fpl_agent.gw_summary import gw_summary

    entry = args.entry or settings.entry_id
    if entry is None:
        print("gw-summary skipped: no FPL_ENTRY_ID")
        return 0
    text = gw_summary(FPLClient(), entry, args.gw or None)
    print(text)
    if args.notify:
        notify.send(text)
    return 0


def _export(db, args: argparse.Namespace) -> None:
    if getattr(args, "export", None):
        db.export_parquet(args.export)


def plan(args: argparse.Namespace, settings: Settings) -> int:
    """Weekly decision. Dry unless AGENT_MODE=live; never needs credentials in dry mode."""
    from pathlib import Path

    from fpl_agent.agent import RunOptions, run_weekly

    opts = RunOptions(
        season=int(args.season), horizon=args.horizon,
        entry_id=args.entry or settings.entry_id, force=args.force,
        use_chips=not args.no_chips, samples=args.samples,
        out_dir=Path(args.out) if args.out else None, notify=args.notify,
        team_dir=Path(args.team_dir) if args.team_dir else None,
        transfer_search=not args.no_transfer_search,
    )  # fmt: skip
    db = _open_db(args)
    res = run_weekly(db, settings, opts)
    _export(db, args)
    print(res.report)
    return res.exit_code


def _parse_set(items: list[str]) -> dict:
    """`key=value` corrections -> Observation fields (chips as `chip:<name>=<state>`)."""
    out: dict = {"chips": {}}
    for item in items:
        key, sep, val = item.partition("=")
        key, val = key.strip(), val.strip()
        if not sep or not val:
            raise ValueError(f"expected key=value, got {item!r}")
        if key.startswith("chip:"):
            out["chips"][key[5:]] = val
        elif key in ("free_transfers", "transfers_made"):
            out[key] = int(val)
        elif key == "bank":
            out[key] = val
        else:
            raise ValueError(f"cannot correct {key!r}: use free_transfers, bank, transfers_made, "
                             "chip:<name>, or a JSON file with players for the squad")  # fmt: skip
    return out


def team_cmd(args: argparse.Namespace, settings: Settings) -> int:
    """Add a screen read or a correction, or show the merged current team. Local only."""
    from datetime import UTC, datetime
    from pathlib import Path

    from pydantic import ValidationError

    from fpl_agent.rules import Rules
    from fpl_agent.team import current_team, public_view, store
    from fpl_agent.team.observation import Observation, resolve
    from fpl_agent.team.report import team_lines

    root = Path(args.team_dir)
    fpl = FPLClient()
    raw = fpl.bootstrap_raw()
    ev = next_event(Bootstrap.model_validate(raw))
    if ev is None:
        print("no upcoming gameweek")
        return 2
    now = datetime.now(UTC)
    entry = args.entry or settings.entry_id
    if args.action in ("add", "correct"):
        try:
            if args.action == "add":
                text = (
                    sys.stdin.read()
                    if args.file == "-"
                    else Path(args.file).read_text(encoding="utf-8")
                )
                data = json.loads(text)
            else:
                data = {"kind": "correction", **_parse_set(args.set or []),
                        "observed_at": now.isoformat(), "note": args.note or ""}  # fmt: skip
            data.setdefault("entry", entry)
            data.setdefault("gameweek", ev.id)
            data.setdefault("season", int(args.season))
            obs = Observation.model_validate(data)
        except (ValidationError, ValueError, OSError) as exc:
            print(f"rejected: {exc}")
            return 2
        r = resolve(obs, raw, fpl.fixtures_raw())
        names = {e["id"]: e.get("web_name", str(e["id"])) for e in raw["elements"]}
        for p, e in zip(obs.players, r.elements, strict=True):
            print(f"  {p.name}: " + (f"{names[e]} (id {e})" if e is not None else "UNRESOLVED"))
        for msg in r.problems:
            print(f"unresolved: {msg}")
        for msg in r.errors:
            print(f"problem: {msg}")
        if args.check:
            print("checked only: nothing saved")
            return 0 if not r.errors else 2
        print(f"saved {store.save(root, obs)}")
        entry = obs.entry
    if not entry:
        print("no entry id: pass --entry or set FPL_ENTRY_ID")
        return 2
    rules = Rules.nearest(int(args.season))
    pv = public_view(entry, ev.id,
                     fpl.entry_picks_raw(entry, ev.id - 1) if ev.id > 1 else {"picks": []},
                     fpl.entry_transfers_raw(entry), fpl.entry_history_raw(entry), raw, rules,
                     now)  # fmt: skip
    team = current_team(entry=entry, season=int(args.season), gameweek=ev.id, now=now,
                        rules=rules, bootstrap=raw, public=pv, root=root,
                        fixtures=fpl.fixtures_raw)  # fmt: skip
    if args.json:
        print(json.dumps(team.as_dict(), indent=2, default=str))
    else:
        print("\n".join(team_lines(team)))
        for q in team.questions(True):
            print(f"open: {q}")
    return 0


def review_cmd(args: argparse.Namespace) -> int:
    from fpl_agent import review

    db = _open_db(args)
    season = int(args.season)
    if args.gw == 0:  # latest gameweek with official points
        row = db.con.execute(
            "SELECT max(gw) FROM fpl_points_gw WHERE season = ?", [season]).fetchone()  # fmt: skip
        args.gw = int(row[0] or 0)
    out = {
        "prediction": review.prediction_review(db, season, args.gw),
        "decision": review.decision_review(db, season, args.gw),
        "season": review.summarize(db, season),
    }
    _export(db, args)
    print(json.dumps(out, indent=2, default=str))
    return 0


def lessons_cmd(args: argparse.Namespace, settings: Settings) -> int:
    """Find the finished gameweek's mistakes, store the lessons the next plan reads."""
    from fpl_agent import lessons, notify

    entry = args.entry or settings.entry_id
    if entry is None:
        print("lessons skipped: no FPL_ENTRY_ID")
        return 0
    fpl = FPLClient()
    gw = args.gw
    if gw == 0:  # latest finished gameweek
        done = [e["id"] for e in fpl.bootstrap_raw().get("events", []) if e.get("finished")]
        if not done:
            print("lessons skipped: no finished gameweek yet")
            return 0
        gw = max(done)
    db = _open_db(args)
    text = lessons.run(db, fpl, int(args.season), gw, entry)
    _export(db, args)
    print(text)
    if args.notify:
        notify.send(text)
    return 0


def explain_cmd(args: argparse.Namespace) -> int:
    """Why a player projects as he does: fixture, minutes, expected points by source."""
    db = _open_db(args)
    season, gw = int(args.season), args.gw
    if not gw:  # 0 = the latest gameweek with a stored plan
        gw = (
            db.con.execute("SELECT max(gw) FROM projections WHERE season = ?", [season]).fetchone()[
                0
            ]
            or 0
        )
    run = db.con.execute(
        "SELECT run_id FROM projections WHERE season = ? AND gw = ? "
        "ORDER BY created_at DESC LIMIT 1", [season, gw]).fetchone()  # fmt: skip
    if not run:
        print(f"no stored projection for GW{gw}: run the plan first")
        return 1
    teams = dict(db.con.execute("SELECT team_id, name FROM teams").fetchall())
    for needle in [n.strip() for n in args.players.split(",") if n.strip()]:
        rows = db.con.execute(
            "SELECT p.player_id, p.name, pr.xpts, pr.detail, f.team_id, f.status, f.chance_next "
            "FROM players p JOIN projections pr ON pr.player_id = p.player_id AND pr.run_id = ? "
            "AND pr.gw = ? LEFT JOIN fpl_players_gw f ON f.player_id = p.player_id "
            "AND f.season = ? AND f.gw = ? WHERE lower(p.name) LIKE ? "
            "QUALIFY row_number() OVER (PARTITION BY p.player_id ORDER BY f.snapshot_at DESC) = 1",
            [run[0], gw, season, gw, f"%{needle.lower()}%"],
        ).fetchall()  # fmt: skip
        for _pid, name, xpts, detail, team_id, status, chance in rows:
            d = json.loads(detail)
            fx = db.con.execute(
                "SELECT home_team_id, away_team_id, kickoff FROM matches WHERE season = ? "
                "AND matchday = ? AND competition_id = 'ENG1' AND (home_team_id = ? "
                "OR away_team_id = ?)", [season, gw, team_id, team_id]).fetchall()  # fmt: skip
            opp = [f"{teams.get(h)} v {teams.get(a)} ({k})" for h, a, k in fx] or ["no fixture"]
            comps = ", ".join(f"{k} {v:.2f}" for k, v in sorted(d.get("components", {}).items()))
            print(f"{name} [{teams.get(team_id)}] status={status} chance={chance}")
            print(f"  fixture: {'; '.join(opp)}")
            print(
                f"  expected points {xpts:.2f}  minutes {d.get('exp_minutes', 0):.0f}  "
                f"P(blank) {d.get('p_zero', 0):.0%}  P(10+) {d.get('p10', 0):.0%}  "
                f"range {d.get('q10', 0):.0f}-{d.get('q90', 0):.0f}"
            )
            print(f"  by source: {comps}")
            if "p_start" in d:
                print(f"  P(start) {d['p_start']:.0%}  availability {d.get('availability', 1):.0%}")
            if d.get("workload"):
                print(f"  workload: {d['workload']}")
    return 0


def send_cmd(args: argparse.Namespace) -> int:
    """Post a file to Discord: as the reply to a slash command when a token is given (it lasts
    15 minutes), else, or when that fails and --fallback is set, to NOTIFY_WEBHOOK."""
    import os
    from pathlib import Path

    from fpl_agent import notify

    path = Path(args.file)
    body = path.read_text(encoding="utf-8").strip() if path.is_file() else ""
    message = "\n\n".join(p for p in (args.header, body or args.empty) if p)
    app = os.environ.get("DISCORD_APP_ID", "")
    if args.discord_token and app:
        if notify.send(message, webhook=notify.interaction_url(app, args.discord_token)):
            return 0
        if not args.fallback:
            return 1
    return 0 if notify.send(message) else 1


def backtest_cmd(args: argparse.Namespace) -> int:
    from fpl_agent.model import backtest
    from fpl_agent.model.simulate import SimConfig

    db = _open_db(args)
    gws = list(range(args.from_gw, args.to_gw + 1))
    if args.outage_from:
        from datetime import date
        from pathlib import Path

        out = backtest.outage_ablation(db, int(args.season), gws,
                                       date.fromisoformat(args.outage_from),
                                       SimConfig(n=args.samples))  # fmt: skip
        print(json.dumps(out, indent=2))
        if args.out:
            Path(args.out).write_text(json.dumps(out, indent=2), encoding="utf-8")
        return 0 if out["status"] == "ok" else 2
    res = backtest.projection_backtest(db, int(args.season), gws, SimConfig(n=args.samples))
    if res.empty:
        print("no gameweeks could be back-tested (not enough history in the database)")
        return 2
    summary = backtest.summarize(res)
    print(summary.round(3).to_string(index=False))
    print(backtest.paired_comparison(res).round(3).to_string(index=False))
    print(json.dumps(backtest.beats_baselines(res), indent=2))
    if args.out:
        res.to_csv(args.out, index=False)
    return 0


def replay_cmd(args: argparse.Namespace) -> int:
    from fpl_agent.model import replay

    db = _open_db(args)
    cfg = replay.ReplayConfig(horizon=args.horizon, samples=args.samples,
                              use_chips=not args.no_chips)  # fmt: skip
    cfg = replay.tuned(cfg, args.set or [])
    if args.set:
        print("settings: " + ", ".join(args.set))
    gws = list(range(args.from_gw, (args.to_gw or 38) + 1))
    res = replay.replay_season(db, int(args.season), gws, cfg, progress=lambda w: print(
        f"GW{w.gw}: {w.points} points, {w.transfers} transfers, {w.hits} hits"
        + (f", {w.chip}" if w.chip else ""), flush=True))  # fmt: skip
    if not res.weeks:
        print("no gameweeks could be replayed (no points for that season in the database)")
        return 2
    print(res.summary())
    if args.out:
        res.frame().to_csv(args.out, index=False)
    return 0


def retro_cmd(args: argparse.Namespace, settings: Settings) -> int:
    from fpl_agent.model import replay, retro
    from fpl_agent.solver.chips import ChipConfig
    from fpl_agent.solver.planner import PlannerConfig

    entry = args.entry or settings.entry_id
    if entry is None:
        print("FPL_ENTRY_ID is not set: cannot read your team")
        return 2
    db = _open_db(args)
    cfg = replay.ReplayConfig(horizon=args.horizon, samples=args.samples,
                              use_chips=not args.no_chips, planner=PlannerConfig(),
                              chips=ChipConfig())  # fmt: skip
    cfg = replay.tuned(cfg, args.set or [])
    report = retro.run(db, int(args.season), args.gw, int(entry), cfg)
    print(report)
    if args.out:
        from pathlib import Path

        Path(args.out).write_text(report + "\n", encoding="utf-8")
    return 0


def features_cmd(args: argparse.Namespace) -> int:
    from fpl_agent import learning
    from fpl_agent.model import overlays

    db = _open_db(args)
    st = learning.current_state(db)
    promoted = (st or {}).get("config", {}).get("features") if st else None
    for name, mode in overlays.modes(promoted).items():
        env = os.environ.get(f"FEATURE_{name.upper()}")
        src = "env" if env else (f"learning state v{st['version']}" if st else "default")
        print(f"{name}: {mode} ({src})")
    if st:
        print(f"calibration: {st['config'].get('calibration') or 'none'}")
    return 0


def evaluate_cmd(args: argparse.Namespace) -> int:
    from fpl_agent import learning

    db = _open_db(args)
    gw = args.gw or _latest_points_gw(db, int(args.season))
    out = learning.evaluate_gw(db, int(args.season), gw)
    for c in (out.get("comparisons") or {}).values():  # per-player rows stay in the database
        if isinstance(c.get("affected"), list):
            c["affected"] = len(c["affected"])
    _export(db, args)
    print(json.dumps(out, indent=2, default=str))
    return 0


def learn_cmd(args: argparse.Namespace) -> int:
    from fpl_agent import learning

    db = _open_db(args)
    if args.history:
        print(learning.history(db).to_string(index=False))
        return 0
    if args.rollback:
        res = learning.rollback(db, args.to)
    else:
        gw = args.gw or _latest_points_gw(db, int(args.season))
        res = learning.weekly_update(db, int(args.season), gw)
    _export(db, args)
    print(res.text())
    return 0


def walk_forward_cmd(args: argparse.Namespace) -> int:
    from fpl_agent import learning

    db = _open_db(args)
    res = learning.walk_forward(db, int(args.season), list(range(args.from_gw, args.to_gw + 1)),
                                refit_every=args.refit_every)  # fmt: skip
    print(json.dumps(res, indent=2, default=str))
    if args.out:
        from pathlib import Path

        Path(args.out).write_text(json.dumps(res, indent=2, default=str), encoding="utf-8")
    return 0 if res.get("available") else 2


def _latest_points_gw(db, season: int) -> int:
    row = db.con.execute("SELECT max(gw) FROM fpl_points_gw WHERE season = ?", [season]).fetchone()
    return int(row[0] or 0)


def verify_export_cmd(args: argparse.Namespace) -> int:
    """Check an export folder against its manifest; non-zero when it must not be published."""
    from fpl_agent.db.database import missing_tables, verify_export

    problems = verify_export(args.dir)
    if args.complete and not problems:
        # a fresh export must hold every declared table (empty ones too); only an older export
        # being restored may lack tables added since
        problems = [f"{n}: declared table not in the export" for n in missing_tables(args.dir)]
    for p in problems:
        print(f"export problem: {p}")
    if not problems:
        print(f"export {args.dir} is complete and matches its manifest")
    return 1 if problems else 0


def repair_undo_cmd(args: argparse.Namespace) -> int:
    """Without an id: the journal of automatic repairs (read only). With one: undo that repair
    exactly, or change nothing and exit 1 when the data changed since. A database without the
    full declared schema is refused, so an undo never adds tables to the file."""
    import duckdb

    from fpl_agent.db.database import FootballDB
    from fpl_agent.db.quality import RepairConflict, rollback_repair
    from fpl_agent.db.schema import TABLES

    try:
        con = duckdb.connect(args.db, read_only=True)
    except duckdb.Error as e:
        print(f"not undone: cannot open {args.db}: {type(e).__name__}")
        return 1
    try:
        sql = "SELECT table_name FROM duckdb_tables() WHERE schema_name = 'main'"
        have = {r[0] for r in con.execute(sql).fetchall()}
        rows = []
        if "repair_log" in have:
            rows = con.execute(
                "SELECT repair_id, table_name, action, count(*), any_value(reason), "
                "max(rolled_back_at) FROM repair_log GROUP BY ALL ORDER BY ALL"
            ).fetchall()
    finally:
        con.close()
    if not args.repair_id:
        for rid, table, action, n, why, back in rows:
            state = f"rolled back {back}" if back else "active"
            print(f"{rid}  {table} {action} {n}  ({why}; {state})")
        if not rows:
            print("no journalled repairs")
        return 0
    missing = sorted(set(TABLES) - have)
    if missing:
        print(f"not undone: {args.db} lacks declared tables {', '.join(missing)}")
        return 1
    db = FootballDB(args.db)
    try:
        restored = rollback_repair(db, args.repair_id)
    except RepairConflict as e:
        print(f"not undone: {e}")
        return 1
    finally:
        db.close()
    if not restored:
        print(f"{args.repair_id} was already undone; nothing changed")
        return 0
    print(f"undone {args.repair_id}: restored {restored}")
    return 0


REPAIRS_HELP = (
    "apply needed automatic repair/quarantine changes (journalled; see repair-undo). Off by "
    "default: a needed change then blocks the run with exit 3, unapplied"
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="fpl-agent")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="show dry/live mode and which settings are missing")
    tc = sub.add_parser("token-check", help="sign in to FPL once; alert if the token is dead")
    tc.add_argument("--no-notify", action="store_true")
    sub.add_parser("snapshot", help="pull public FPL data and store a point-in-time snapshot")
    u = sub.add_parser("understat", help="pull Understat xG data and map players to FPL ids")
    u.add_argument("--season", default="2026", help="start year, e.g. 2026 for 2026/27")
    u.add_argument(
        "--players", action="store_true", help="also pull per-player match + shot history"
    )
    u.add_argument("--limit", type=int, default=None, help="cap players pulled (testing)")
    d = sub.add_parser("db-update", help="update the football database from all sources")
    d.add_argument("--db", default="data_cache/football.duckdb")
    d.add_argument("--season", default="2026")
    d.add_argument("--football-data", default="E0,E1", help="comma list of divisions")
    d.add_argument("--points", action="store_true", help="also load official FPL points per GW")
    d.add_argument("--players", action="store_true", help="also load Understat player histories")
    d.add_argument("--limit", type=int, default=25, help="max players for --players")
    d.add_argument("--export", default=None, help="write parquet files to this directory")
    d.add_argument("--import-dir", default=None, help="load previously exported parquet first")
    d.add_argument("--fotmob", default="", help="'all' or comma list of competition ids")
    d.add_argument("--fotmob-matches", type=int, default=60, help="match pages per competition")
    d.add_argument("--understat-leagues", default="EPL", help="comma list, e.g. EPL,La_liga")
    d.add_argument("--repairs", action="store_true", help=REPAIRS_HELP)
    b = sub.add_parser("backfill", help="fill history from 2017/18 (resumable, bounded per run)")
    b.add_argument("--db", default="data_cache/football.duckdb")
    b.add_argument("--start", type=int, default=2017)
    b.add_argument("--end", type=int, default=2026)
    b.add_argument("--competitions", default="", help="comma list of competition ids (default all)")
    b.add_argument("--sources", default="football-data,understat,fotmob,vaastav")
    b.add_argument("--fotmob-matches", type=int, default=400)
    b.add_argument(
        "--max-minutes",
        type=float,
        default=None,
        help="stop starting new steps after this long, and save the progress",
    )
    b.add_argument("--export", default=None)
    b.add_argument("--import-dir", default=None)
    b.add_argument("--repairs", action="store_true", help=REPAIRS_HELP)
    pl = sub.add_parser(
        "plan", help="weekly decision: transfers, chip, XI, captain (dry by default)"
    )
    pl.add_argument("--db", default="data_cache/football.duckdb")
    pl.add_argument("--import-dir", default=None)
    pl.add_argument("--season", default="2026")
    pl.add_argument("--entry", type=int, default=None, help="FPL team id (or FPL_ENTRY_ID)")
    pl.add_argument("--horizon", type=int, default=8)
    pl.add_argument("--samples", type=int, default=1000)
    pl.add_argument("--force", action="store_true", help="ignore the deadline-window gate")
    pl.add_argument("--no-chips", action="store_true")
    pl.add_argument("--no-transfer-search", action="store_true",
                    help="skip screening every single and double transfer (faster)")  # fmt: skip
    pl.add_argument("--export", default=None, help="write the database as parquet here")
    pl.add_argument("--out", default=None, help="write gw<N>.md and gw<N>.json here")
    pl.add_argument("--notify", action="store_true", help="send the report to NOTIFY_WEBHOOK")
    pl.add_argument("--team-dir", default="data_cache/team",
                    help="stored screen reads and corrections to merge (dry mode)")  # fmt: skip
    tm = sub.add_parser("team", help="current team: add a screen read or correction, or show it")
    tm.add_argument("action", choices=["show", "add", "correct"])
    tm.add_argument("--entry", type=int, default=None, help="FPL team id (or FPL_ENTRY_ID)")
    tm.add_argument("--season", default="2026")
    tm.add_argument("--team-dir", default="data_cache/team")
    tm.add_argument("--file", default="-", help="add: observation JSON file, or - for stdin")
    tm.add_argument(
        "--set",
        action="append",
        help="correct: free_transfers=N, bank=0.5, transfers_made=N, chip:freehit=used",
    )
    tm.add_argument("--note", default="", help="correct: why (kept with the correction)")
    tm.add_argument("--check", action="store_true", help="add: validate and resolve, save nothing")
    tm.add_argument("--json", action="store_true", help="show: print the merged team as JSON")
    rv = sub.add_parser("review", help="score a finished gameweek: predictions and decisions")
    rv.add_argument("--db", default="data_cache/football.duckdb")
    rv.add_argument("--import-dir", default=None)
    rv.add_argument("--season", default="2026")
    rv.add_argument("--export", default=None, help="write the database as parquet here")
    rv.add_argument("--gw", type=int, default=0, help="0 = latest gameweek with points")
    ls = sub.add_parser("lessons", help="find a gameweek's mistakes and store the lessons")
    ls.add_argument("--db", default="data_cache/football.duckdb")
    ls.add_argument("--import-dir", default=None)
    ls.add_argument("--season", default="2026")
    ls.add_argument("--entry", type=int, default=None, help="FPL team id (or FPL_ENTRY_ID)")
    ls.add_argument("--gw", type=int, default=0, help="0 = latest finished gameweek")
    ls.add_argument("--export", default=None, help="write the database as parquet here")
    ls.add_argument("--notify", action="store_true", help="send the lessons to NOTIFY_WEBHOOK")
    gs = sub.add_parser("gw-summary", help="how your team did in the last finished gameweek")
    gs.add_argument("--entry", type=int, default=None, help="FPL team id (or FPL_ENTRY_ID)")
    gs.add_argument("--gw", type=int, default=0, help="0 = latest finished gameweek")
    gs.add_argument("--notify", action="store_true", help="send it to NOTIFY_WEBHOOK")
    ex = sub.add_parser("explain", help="why players project as they do (needs a stored plan)")
    ex.add_argument("--db", default="data_cache/football.duckdb")
    ex.add_argument("--import-dir", default=None)
    ex.add_argument("--season", default="2026")
    ex.add_argument("--gw", type=int, default=0, help="0 = latest gameweek with a stored plan")
    ex.add_argument("--players", required=True, help="comma-separated name fragments")
    se = sub.add_parser("send", help="post a file to Discord (slash-command reply or webhook)")
    se.add_argument("--file", required=True)
    se.add_argument("--header", default="", help="line put above the file's text")
    se.add_argument("--empty", default="(nothing to report)", help="text when the file is empty")
    se.add_argument("--discord-token", default="", help="interaction token from the Discord bot")
    se.add_argument("--fallback", action="store_true", help="use NOTIFY_WEBHOOK if the reply fails")
    bt = sub.add_parser("backtest", help="point-in-time accuracy of the projection stack")
    bt.add_argument("--db", default="data_cache/football.duckdb")
    bt.add_argument("--import-dir", default=None)
    bt.add_argument("--season", default="2025")
    bt.add_argument("--from-gw", type=int, default=10)
    bt.add_argument("--to-gw", type=int, default=20)
    bt.add_argument("--samples", type=int, default=600)
    bt.add_argument("--out", default=None)
    bt.add_argument("--outage-from", default=None,
                    help="YYYY-MM-DD: compare with FotMob/Understat cut off then")  # fmt: skip
    rp = sub.add_parser("replay", help="run the agent through a past season, scored on real points")
    rp.add_argument("--db", default="data_cache/football.duckdb")
    rp.add_argument("--import-dir", default=None)
    rp.add_argument("--season", default="2025")
    rp.add_argument("--from-gw", type=int, default=1)
    rp.add_argument("--to-gw", type=int, default=None, help="last gameweek (default: the last)")
    rp.add_argument("--horizon", type=int, default=4)
    rp.add_argument("--samples", type=int, default=300)
    rp.add_argument("--no-chips", action="store_true")
    rp.add_argument("--set", action="append", help="override a setting, e.g. hit_buffer=1.5")
    rp.add_argument("--out", default=None)
    rt = sub.add_parser(
        "retro", help="what the agent would decide for a gameweek, against your team"
    )
    rt.add_argument("--db", default="data_cache/football.duckdb")
    rt.add_argument("--import-dir", default=None)
    rt.add_argument("--season", default="2026")
    rt.add_argument("--gw", type=int, required=True)
    rt.add_argument("--entry", type=int, default=None, help="FPL team id (or FPL_ENTRY_ID)")
    rt.add_argument("--horizon", type=int, default=8)
    rt.add_argument("--samples", type=int, default=1000)
    rt.add_argument("--no-chips", action="store_true")
    rt.add_argument("--set", action="append", help="override a setting, e.g. hit_buffer=1.5")
    rt.add_argument("--out", default=None)
    fe = sub.add_parser("features", help="feature flags in force (env, learning state, default)")
    fe.add_argument("--db", default="data_cache/football.duckdb")
    fe.add_argument("--import-dir", default=None)
    ev = sub.add_parser("evaluate", help="score the forecasts issued before a final gameweek")
    ev.add_argument("--db", default="data_cache/football.duckdb")
    ev.add_argument("--import-dir", default=None)
    ev.add_argument("--season", default="2026")
    ev.add_argument("--gw", type=int, default=0, help="0 = latest gameweek with points")
    ev.add_argument("--export", default=None)
    le = sub.add_parser("learn", help="weekly learning update: candidate vs current, or rollback")
    le.add_argument("--db", default="data_cache/football.duckdb")
    le.add_argument("--import-dir", default=None)
    le.add_argument("--season", default="2026")
    le.add_argument("--gw", type=int, default=0, help="0 = latest gameweek with points")
    le.add_argument("--rollback", action="store_true", help="make the previous version current")
    le.add_argument("--to", type=int, default=None, help="with --rollback: this version")
    le.add_argument("--history", action="store_true", help="list every learning-state version")
    le.add_argument("--export", default=None)
    wf = sub.add_parser("walk-forward", help="chronological evaluation of the workload feature")
    wf.add_argument("--db", default="data_cache/football.duckdb")
    wf.add_argument("--import-dir", default=None)
    wf.add_argument("--season", default="2025")
    wf.add_argument("--from-gw", type=int, default=6)
    wf.add_argument("--to-gw", type=int, default=38)
    wf.add_argument("--refit-every", type=int, default=4)
    wf.add_argument("--out", default=None)
    ve = sub.add_parser("verify-export", help="check an export folder against its manifest")
    ve.add_argument("dir")
    ve.add_argument(
        "--complete",
        action="store_true",
        help="also require every declared table (used before publishing)",
    )
    ru = sub.add_parser(
        "repair-undo", help="list journalled repairs, or undo one exactly (back up first)"
    )
    ru.add_argument("--db", default="data_cache/football.duckdb")
    ru.add_argument("repair_id", nargs="?", help="omit to list the journal")
    from fpl_agent.web import cli as web_cli

    web_cli.add_parser(sub)
    from fpl_agent import ops_cli

    ops_cli.add_parsers(sub)
    args = parser.parse_args(argv)
    if args.cmd == "verify-export":
        return verify_export_cmd(args)
    if args.cmd == "repair-undo":
        return repair_undo_cmd(args)
    if args.cmd == "web":
        return web_cli.run(args)
    if args.cmd in ops_cli.COMMANDS:
        return ops_cli.run(args)
    settings = Settings.from_env()
    extra = {
        "features": features_cmd,
        "evaluate": evaluate_cmd,
        "learn": learn_cmd,
        "walk-forward": walk_forward_cmd,
    }
    if args.cmd in extra:
        return extra[args.cmd](args)
    if args.cmd == "explain":
        return explain_cmd(args)
    if args.cmd == "status":
        return status(settings)
    if args.cmd == "token-check":
        return token_check(settings, not args.no_notify)
    if args.cmd == "snapshot":
        return snapshot(settings)
    if args.cmd == "db-update":
        return db_update(args)
    if args.cmd == "backfill":
        return backfill(args)
    if args.cmd == "plan":
        return plan(args, settings)
    if args.cmd == "team":
        return team_cmd(args, settings)
    if args.cmd == "review":
        return review_cmd(args)
    if args.cmd == "lessons":
        return lessons_cmd(args, settings)
    if args.cmd == "gw-summary":
        return gw_summary_cmd(args, settings)
    if args.cmd == "backtest":
        return backtest_cmd(args)
    if args.cmd == "send":
        return send_cmd(args)
    if args.cmd == "replay":
        return replay_cmd(args)
    if args.cmd == "retro":
        return retro_cmd(args, settings)
    if args.cmd == "understat":
        return understat(settings, args.season, args.players, args.limit)
    return 2


if __name__ == "__main__":
    sys.exit(main())
