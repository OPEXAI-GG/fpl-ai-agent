"""The weekly issue-and-record cycle, on FPL's own public data alone.

The model's track record grows only from forecasts that were stored before each deadline. This
module keeps that going without FotMob or Understat (both unavailable since November 2026) and
without anyone's team:

* every run **observes** FPL: one compact row per player (price, ownership, availability flags,
  net transfers, FPL's own expected points), stamped with the time it was seen. Over a season this
  is the history the price, alert and ownership work needs, and the past seasons lack;
* inside the forecast window of a gameweek it **issues** the shared forecast (the same simulation
  the plan and the website use), registers it through `pit` and records the `issued` variant
  exactly as a plan would receive it;
* it writes a **commitment** for each issued forecast: a SHA-256 of its canonical rows. The digest
  is published before the deadline and the forecast itself after it, so anyone can check that the
  published forecast is the one that existed in time (see `track_record`).

Nothing here signs in to FPL, reads a manager's squad, plans transfers or notifies anyone.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pandas as pd

from fpl_agent import pit
from fpl_agent.db.database import FootballDB

log = logging.getLogger(__name__)

OPEN_H = 30.0  # the first forecast of a gameweek is issued from this many hours before it
FINAL_H = 6.0  # and a final one inside this window, after the press conferences
CLOSE_H = 0.75  # nothing is started later than this: the run must finish before the deadline
HASH_ALGO = "sha256/v1"  # canonical rows: season, gw, player_id, xpts, p_start (4 dp), sorted

OBS_FIELDS = {  # fpl_observations column -> bootstrap element field
    "now_cost": "now_cost",
    "selected_by_percent": "selected_by_percent",
    "status": "status",
    "chance_next": "chance_of_playing_next_round",
    "news": "news",
    "news_added": "news_added",
    "transfers_in_event": "transfers_in_event",
    "transfers_out_event": "transfers_out_event",
    "cost_change_event": "cost_change_event",
    "ep_next": "ep_next",
    "form": "form",
}


# ---- observation ------------------------------------------------------------------------------
def _num(v: Any) -> float | None:
    try:
        return None if v is None or v == "" else float(v)
    except (TypeError, ValueError):
        return None


def observe(db: FootballDB, raw: dict[str, Any], season: int, at: datetime | None = None) -> int:
    """Store one row per player from a bootstrap response, stamped `at` (naive UTC). Re-running
    with the same stamp replaces the same rows, so a retried run never duplicates them."""
    at = pit.utc(at or datetime.now(UTC))
    nxt = next((e["id"] for e in raw.get("events", []) if e.get("is_next")), None)
    rows = []
    for e in raw.get("elements", []):
        rows.append({
            "season": season, "gw": nxt, "observed_at": at, "fpl_id": int(e["id"]),
            "now_cost": e.get("now_cost"),
            "selected_by_percent": _num(e.get("selected_by_percent")),
            "status": e.get("status"), "chance_next": e.get("chance_of_playing_next_round"),
            "news": e.get("news") or None, "news_added": pit.utc(e.get("news_added")),
            "transfers_in_event": e.get("transfers_in_event"),
            "transfers_out_event": e.get("transfers_out_event"),
            "cost_change_event": e.get("cost_change_event"),
            "ep_next": _num(e.get("ep_next")), "form": _num(e.get("form")),
        })  # fmt: skip
    if not rows:
        return 0
    df = pd.DataFrame(rows)
    for c in ("now_cost", "chance_next", "transfers_in_event", "transfers_out_event",
              "cost_change_event", "gw"):  # fmt: skip
        df[c] = pd.to_numeric(df[c], errors="coerce").astype("Int64")
    n = db.upsert("fpl_observations", df)
    db.log("fpl", "fpl_observations", n, f"observed {at:%Y-%m-%d %H:%M}")
    return n


def observations(db: FootballDB, season: int, since: datetime | None = None) -> pd.DataFrame:
    sql = "SELECT * FROM fpl_observations WHERE season = ?"
    params: list = [season]
    if since is not None:
        sql += " AND observed_at >= ?"
        params.append(pit.utc(since))
    return db.query(sql + " ORDER BY observed_at, fpl_id", params)


# ---- when to issue ----------------------------------------------------------------------------
@dataclass(frozen=True)
class Due:
    due: bool
    reason: str
    gw: int | None = None
    hours: float | None = None
    stage: str = ""  # "first" or "final"


def last_issued(db: FootballDB, season: int, gw: int) -> datetime | None:
    """When the newest registered primary live forecast of `gw` was made, or None."""
    row = db.con.execute(
        "SELECT max(created_at) FROM forecast_runs WHERE season = ? AND first_gw = ? "
        "AND variant = 'primary' AND kind = 'live'",
        [season, gw],
    ).fetchone()
    return pit.utc(row[0]) if row and row[0] is not None else None


def due(db: FootballDB, season: int, gw: int | None, deadline: datetime | None,
        now: datetime | None = None) -> Due:  # fmt: skip
    """Whether a forecast should be issued now: once when the gameweek's window opens (OPEN_H),
    and once more inside the final window (FINAL_H), never after CLOSE_H before the deadline."""
    if gw is None or deadline is None:
        return Due(False, "no upcoming gameweek")
    now_u = pit.utc(now or datetime.now(UTC))
    hours = (pit.utc(deadline) - now_u).total_seconds() / 3600
    if hours < CLOSE_H:
        return Due(False, f"GW{gw} deadline is {hours:.1f}h away: too late to issue", gw, hours)
    if hours > OPEN_H:
        return Due(False, f"GW{gw} deadline is {hours:.0f}h away: window opens at {OPEN_H:.0f}h",
                   gw, hours)  # fmt: skip
    last = last_issued(db, season, gw)
    if last is None or (pit.utc(deadline) - last).total_seconds() / 3600 > OPEN_H:
        return Due(True, f"GW{gw}: first forecast ({hours:.1f}h before the deadline)", gw, hours,
                   "first")  # fmt: skip
    if hours <= FINAL_H and (pit.utc(deadline) - last).total_seconds() / 3600 > FINAL_H:
        return Due(True, f"GW{gw}: final forecast ({hours:.1f}h before the deadline)", gw, hours,
                   "final")  # fmt: skip
    return Due(False, f"GW{gw}: already issued at {last:%Y-%m-%d %H:%M} UTC", gw, hours)


# ---- commitment -------------------------------------------------------------------------------
def canonical(db: FootballDB, run_id: str) -> list[list]:
    """The forecast rows a commitment covers, in a fixed order and precision."""
    df = db.query(
        "SELECT season, gw, player_id, xpts, detail FROM projections WHERE run_id = ?", [run_id]
    )
    if df.empty:
        raise ValueError(f"no projection rows for run {run_id}")
    rows = []
    for r in df.itertuples():
        d = json.loads(r.detail) if r.detail else {}
        ps = d.get("p_start")
        rows.append([int(r.season), int(r.gw), int(r.player_id), round(float(r.xpts), 4),
                     None if ps is None else round(float(ps), 4)])  # fmt: skip
    return sorted(rows, key=lambda x: (x[1], x[2]))


def digest(rows: list[list]) -> str:
    blob = json.dumps(rows, separators=(",", ":")).encode()
    return hashlib.sha256(blob).hexdigest()


def commit(db: FootballDB, run_id: str) -> dict[str, Any]:
    """Record (idempotently) and return the commitment of a stored forecast run."""
    run = db.con.execute(
        "SELECT season, first_gw, created_at, deadline, eligible FROM forecast_runs "
        "WHERE run_id = ?",
        [run_id],
    ).fetchone()
    if run is None:
        raise ValueError(f"run {run_id} is not registered")
    rows = canonical(db, run_id)
    row = {
        "run_id": run_id, "season": int(run[0]), "gw": int(run[1]), "created_at": run[2],
        "deadline": run[3], "eligible": bool(run[4]), "algo": HASH_ALGO, "digest": digest(rows),
        "rows": len(rows), "committed_at": pit.utc(datetime.now(UTC)),
    }  # fmt: skip
    old = db.con.execute(
        "SELECT digest, committed_at FROM forecast_commitments WHERE run_id = ?", [run_id]
    ).fetchone()
    if old is not None:
        if old[0] != row["digest"]:  # stored rows are never rewritten; this would be a bug
            raise ValueError(f"run {run_id} no longer matches its commitment")
        row["committed_at"] = old[1]
    else:
        db.upsert("forecast_commitments", pd.DataFrame([row]))
    return row


def verify(rows: list[list], expected: str) -> bool:
    return digest(rows) == expected


def public_commitment(c: dict[str, Any]) -> dict[str, Any]:
    """What is published before the deadline: the digest and when, never the forecast."""
    return {k: (v.isoformat() + "Z" if isinstance(v, datetime) else v) for k, v in c.items()}


def reveal(db: FootballDB, run_id: str) -> dict[str, Any]:
    """What is published after the deadline: the rows behind a commitment, to check against it."""
    c = db.con.execute(
        "SELECT digest, algo, season, gw, deadline FROM forecast_commitments WHERE run_id = ?",
        [run_id],
    ).fetchone()
    if c is None:
        raise ValueError(f"run {run_id} has no commitment")
    return {"run_id": run_id, "digest": c[0], "algo": c[1], "season": c[2], "gw": c[3],
            "deadline": c[4].isoformat() + "Z" if c[4] else None,
            "columns": ["season", "gw", "player_id", "xpts", "p_start"],
            "rows": canonical(db, run_id)}  # fmt: skip


# ---- the cycle --------------------------------------------------------------------------------
@dataclass
class IssueResult:
    status: str  # "issued", "observed", "error"
    due: Due
    observed: int = 0
    run_id: str | None = None
    issued_run_id: str | None = None
    commitments: list[dict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def summary(self) -> str:
        lines = [f"issue: {self.status} | {self.due.reason}", f"observed {self.observed} players"]
        if self.run_id:
            lines.append(f"forecast run {self.run_id} (issued variant {self.issued_run_id})")
        for c in self.commitments:
            lines.append(f"commitment GW{c['gw']} {c['run_id']}: {c['algo']} {c['digest']}")
        return "\n".join(lines + self.notes)


def issue_forecast(db: FootballDB, season: int, gw: int, now: datetime, horizon: int = 8,
                   samples: int = 1000) -> tuple[str, str, list[str]]:  # fmt: skip
    """Issue the shared forecast for `gw` onwards with the cutoff `now`: the raw primary run (with
    its experiment arms) and the `issued` variant after the position calibration. Returns
    (primary run id, issued run id, notes)."""
    from fpl_agent import agent
    from fpl_agent.model import calibration, project
    from fpl_agent.rules import Rules

    pool = project.current_pool(db, season, gw)
    if pool.empty:
        raise ValueError(f"no FPL player snapshot for GW{gw}: the update did not load one")
    rules = Rules.nearest(season)
    gws = list(range(gw, min(gw + horizon, 39)))
    fc = agent.forecast(db, season, gws, rules, pool, gw, pit.utc(now), samples)
    notes = list(fc.notes)
    names = dict(db.con.execute("SELECT player_id, name FROM players").fetchall())
    notes += agent.run_experiments(db, fc, rules, pool, names)
    if fc.calibration:
        calibration.apply(fc.proj, fc.calibration)
    template = {"factor": 1.0, "players": [], "note": "shared forecast: no owner memory"}
    issued = agent.record_issued(db, fc, {"calibration": fc.calibration, "template": template})
    return fc.run_id, issued, notes


def run(db: FootballDB, season: int, fpl=None, now: datetime | None = None, update: bool = True,
        force: bool = False, horizon: int = 8, samples: int = 1000, http=None,
        challenger: bool = True) -> IssueResult:  # fmt: skip
    """Observe FPL, and when a forecast is due, refresh the database from FPL and issue it."""
    from fpl_agent.data.fpl_client import FPLClient

    fpl = fpl or FPLClient()
    now = now or datetime.now(UTC)
    try:
        raw = fpl.bootstrap_raw()
    except Exception as exc:  # noqa: BLE001
        return IssueResult("error", Due(False, f"could not read FPL ({type(exc).__name__})"))
    nxt = next((e for e in raw.get("events", []) if e.get("is_next")), None)
    gw = int(nxt["id"]) if nxt else None
    dl = pit.utc(nxt["deadline_time"]) if nxt else None
    if nxt:
        pit.record_events(db, raw, season)
    n = observe(db, raw, season, now)
    d = due(db, season, gw, dl, now)
    if force and gw is not None and not d.due:
        d = Due(True, f"GW{gw}: forced ({d.reason})", gw, d.hours, "forced")
    res = IssueResult("observed", d, observed=n)
    if not d.due:
        return res
    if update:
        from fpl_agent.pipeline import UpdateOptions, run_update

        opts = UpdateOptions(
            season=season, football_data=("E0",), points=True, understat_leagues=()
        )  # FPL and results only
        up = run_update(db, opts, fpl=fpl, http=http, alert=False)
        res.notes.append("update: " + up.message().replace("\n", " | "))
        if up.exit_code != 0:
            res.status = "error"
            res.notes.append("not issued: the FPL update failed its checks")
            return res
    try:
        res.run_id, res.issued_run_id, notes = issue_forecast(db, season, gw, now, horizon,
                                                              samples)  # fmt: skip
        res.notes += notes
    except Exception as exc:  # noqa: BLE001
        log.exception("forecast failed")
        res.status = "error"
        res.notes.append(f"forecast failed: {type(exc).__name__}: {exc}")
        return res
    res.commitments = [commit(db, res.run_id), commit(db, res.issued_run_id)]
    res.status = "issued"
    if challenger:  # shadow only: a failure here never blocks the issued forecast
        from fpl_agent.model import challengers

        try:
            cid = challengers.issue_minutes(db, season, gw, now, res.issued_run_id)
            res.notes.append(f"minutes challenger: {cid or 'no rows'}")
        except Exception as exc:  # noqa: BLE001
            log.warning("minutes challenger failed: %s", exc)
            res.notes.append(f"minutes challenger skipped: {type(exc).__name__}")
    return res


def write_commitments(res: IssueResult, out: Path) -> list[Path]:
    out.mkdir(parents=True, exist_ok=True)
    paths = []
    for c in res.commitments:
        p = out / f"commit-{c['season']}-gw{c['gw']:02d}-{c['run_id']}.json"
        p.write_text(json.dumps(public_commitment(c), indent=2, default=str), encoding="utf-8")
        paths.append(p)
    return paths


# ---- export guard -----------------------------------------------------------------------------
def shrunk_tables(before: Path, after: Path, tables: tuple[str, ...] = (
        "projections", "forecast_runs", "fpl_points_gw", "fpl_players_gw", "reviews",
        "fpl_observations", "forecast_commitments", "matches")) -> list[str]:  # fmt: skip
    """Tables whose new export holds fewer rows than the export it started from. The database is
    append-mostly, so a shrinking table means a broken run, and it must not be published."""
    import pyarrow.parquet as pq

    def rows(d: Path, t: str) -> int | None:
        p = d / f"{t}.parquet"
        return pq.ParquetFile(p).metadata.num_rows if p.exists() else None

    out = []
    for t in tables:
        b, a = rows(before, t), rows(after, t)
        if b and (a or 0) < b:
            out.append(f"{t}: {b} -> {a or 0}")
    return out
