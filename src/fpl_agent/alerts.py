"""Squad alerts from FPL's own availability flags and price pressure.

Between two observations of FPL (`issue.observe`, every few hours) a player can be flagged
(`status`, `chance_of_playing_next_round`) or start moving in price. When that happens to a player
the manager is about to field, captain or sell, the plan they read earlier is out of date. This
module finds those changes and says what they mean for one squad.

Only fields FPL publishes are used: no news feeds, social media or language models (dropped on
4 Nov 2026). An alert is raised only for a change since the look-back start, so the same flag is
not repeated on every run.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pandas as pd

from fpl_agent import pit
from fpl_agent.db.database import FootballDB

AVAILABLE = 100  # chance used when FPL gives none and the status is "a"
STATUS = {"a": "available", "d": "doubtful", "i": "injured", "s": "suspended",
          "u": "unavailable", "n": "not eligible"}  # fmt: skip
ORDER = {"high": 0, "medium": 1, "low": 2}


def chance(status: str | None, value) -> int:
    if value is not None and not pd.isna(value):
        return int(value)
    return AVAILABLE if (status or "a") == "a" else 0


@dataclass(frozen=True)
class Change:
    fpl_id: int
    status_before: str
    status_after: str
    chance_before: int
    chance_after: int
    news: str
    cost_before: int | None
    cost_after: int | None

    @property
    def worse(self) -> bool:
        return self.chance_after < self.chance_before

    @property
    def better(self) -> bool:
        return self.chance_after > self.chance_before


@dataclass(frozen=True)
class Alert:
    severity: str  # high / medium / low
    fpl_id: int
    role: str  # captain / vice / starter / bench
    what: str

    def line(self, name: str) -> str:
        return f"[{self.severity}] {name} ({self.role}): {self.what}"


def changes(db: FootballDB, season: int, since: datetime, until: datetime | None = None
            ) -> list[Change]:  # fmt: skip
    """Flag and price changes between the last observation at or before `since` (or the first
    one after it) and the newest observation up to `until`."""
    since = pit.utc(since)
    until = pit.utc(until or datetime.now(UTC))
    stamps = [pit.utc(r[0]) for r in db.con.execute(
        "SELECT DISTINCT observed_at FROM fpl_observations WHERE season = ? AND observed_at <= ? "
        "ORDER BY observed_at", [season, until]).fetchall()]  # fmt: skip
    if len(stamps) < 2:
        return []
    before = [s for s in stamps if s <= since]
    a = before[-1] if before else stamps[0]
    b = stamps[-1]
    if a == b:
        return []
    q = ("SELECT fpl_id, status, chance_next, news, now_cost FROM fpl_observations "
         "WHERE season = ? AND observed_at = ?")  # fmt: skip
    old = db.query(q, [season, a]).set_index("fpl_id")
    new = db.query(q, [season, b]).set_index("fpl_id")
    out = []
    for fid, r in new.iterrows():
        if fid not in old.index:
            continue
        o = old.loc[fid]
        cb, ca = chance(o["status"], o["chance_next"]), chance(r["status"], r["chance_next"])
        cost_b = None if pd.isna(o["now_cost"]) else int(o["now_cost"])
        cost_a = None if pd.isna(r["now_cost"]) else int(r["now_cost"])
        if cb != ca or (o["status"] or "a") != (r["status"] or "a") or cost_b != cost_a:
            out.append(Change(int(fid), o["status"] or "a", r["status"] or "a", cb, ca,
                              r["news"] or "", cost_b, cost_a))  # fmt: skip
    return out


def for_squad(found: list[Change], xi: list[int], bench: list[int], captain: int | None,
              vice: int | None, selling: list[int] | None = None,
              buying: list[int] | None = None) -> list[Alert]:  # fmt: skip
    """What the changes mean for one squad (all ids are FPL ids). A flag on the captain or a
    starter is high; a vice or a planned signing, medium; a bench player, low. Price moves matter
    only for planned moves (the value of a player you keep is not lost until you sell)."""
    xi_s, bench_s = set(xi), set(bench)
    sell, buy = set(selling or []), set(buying or [])
    out = []
    for c in found:
        role = ("captain" if c.fpl_id == captain else "vice" if c.fpl_id == vice
                else "starter" if c.fpl_id in xi_s else "bench" if c.fpl_id in bench_s
                else "planned signing" if c.fpl_id in buy else None)  # fmt: skip
        if role is None:
            continue
        if c.worse:
            sev = ("high" if role in ("captain", "starter") else
                   "medium" if role in ("vice", "planned signing") else "low")  # fmt: skip
            what = (f"now {STATUS.get(c.status_after, c.status_after)}, "
                    f"{c.chance_after}% to play (was {c.chance_before}%)")  # fmt: skip
            if c.news:
                what += f": {c.news}"
            if role == "captain":
                what += ". Consider moving the armband to the vice"
            elif role == "starter":
                what += ". Check the bench order or a transfer"
            out.append(Alert(sev, c.fpl_id, role, what))
        elif c.better and c.chance_before < 75:
            what = f"back to {c.chance_after}% to play (was {c.chance_before}%)"
            out.append(Alert("low", c.fpl_id, role, what))
        if c.cost_before is not None and c.cost_after is not None and c.cost_after != c.cost_before:
            delta = (c.cost_after - c.cost_before) / 10
            if (c.fpl_id in buy and delta > 0) or (c.fpl_id in sell and delta < 0):
                out.append(Alert("medium", c.fpl_id, role,
                                 f"price moved {delta:+.1f}m since the plan"))  # fmt: skip
    for c in found:  # a player you plan to sell who changed price is worth knowing about too
        if c.fpl_id in sell and c.fpl_id not in xi_s | bench_s | buy and c.cost_after is not None \
                and c.cost_before is not None and c.cost_after < c.cost_before:  # fmt: skip
            fell = (c.cost_after - c.cost_before) / 10
            out.append(Alert("medium", c.fpl_id, "planned sale", f"price fell {fell:+.1f}m"))
    return sorted(out, key=lambda a: (ORDER[a.severity], a.role, a.fpl_id))


def _owner_squad(db: FootballDB, season: int) -> dict | None:
    """The owner's newest stored decision for the upcoming gameweek, in FPL ids."""
    gw = db.con.execute(
        "SELECT gw FROM fpl_observations WHERE season = ? ORDER BY observed_at DESC LIMIT 1",
        [season]).fetchone()  # fmt: skip
    if not gw:
        return None
    row = db.con.execute(
        "SELECT payload FROM decisions WHERE season = ? AND gw = ? ORDER BY created_at DESC "
        "LIMIT 1", [season, gw[0]]).fetchone()  # fmt: skip
    if not row:
        return None
    p = json.loads(row[0])
    ids = dict(db.con.execute(
        "SELECT DISTINCT player_id, fpl_id FROM fpl_players_gw WHERE season = ? AND "
        "player_id IS NOT NULL", [season]).fetchall())  # fmt: skip
    f = lambda xs: [ids[x] for x in xs or [] if x in ids]  # noqa: E731
    return {"xi": f(p.get("xi")), "bench": f(p.get("bench")),
            "captain": ids.get(p.get("captain")), "vice": ids.get(p.get("vice")),
            "selling": f(p.get("transfers_out")), "buying": f(p.get("transfers_in"))}  # fmt: skip


def _public_squad(entry: int) -> dict | None:
    from fpl_agent.data.fpl_client import FPLClient

    fpl = FPLClient()
    raw = fpl.bootstrap_raw()
    cur = next((e["id"] for e in raw["events"] if e.get("is_current")), None)
    if cur is None:
        return None
    picks = fpl.entry_picks_raw(entry, cur)["picks"]
    xi = [p["element"] for p in picks if p["position"] <= 11]
    return {"xi": xi, "bench": [p["element"] for p in picks if p["position"] > 11],
            "captain": next((p["element"] for p in picks if p.get("is_captain")), None),
            "vice": next((p["element"] for p in picks if p.get("is_vice_captain")), None),
            "selling": [], "buying": []}  # fmt: skip


def for_entry(db: FootballDB, season: int, entry: int, hours: float = 6.0,
              now: datetime | None = None, squad: dict | None = None) -> list[Alert]:  # fmt: skip
    """Alerts for a manager's squad over the last `hours`: the owner's stored plan when there is
    one for the upcoming gameweek, otherwise the squad FPL shows publicly."""
    now = now or datetime.now(UTC)
    squad = squad or _owner_squad(db, season) or _public_squad(entry)
    if not squad:
        return []
    found = changes(db, season, now - timedelta(hours=hours), now)
    return for_squad(found, squad["xi"], squad["bench"], squad["captain"], squad["vice"],
                     squad.get("selling"), squad.get("buying"))  # fmt: skip


def names(db: FootballDB, season: int) -> dict[int, str]:
    rows = db.con.execute(
        "SELECT f.fpl_id, any_value(p.name) FROM fpl_players_gw f LEFT JOIN players p "
        "ON p.player_id = f.player_id WHERE f.season = ? GROUP BY f.fpl_id",
        [season]).fetchall()  # fmt: skip
    return {int(a): b or f"#{a}" for a, b in rows}


def format_alerts(found: list[Alert], name: dict[int, str] | None = None) -> str:
    if not found:
        return "No squad alerts: nothing in your team changed since the last check."
    name = name or {}
    head = f"Squad alerts ({len(found)}):"
    return "\n".join([head, *(a.line(name.get(a.fpl_id, f"#{a.fpl_id}")) for a in found)])
