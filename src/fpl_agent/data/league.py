"""Mini-league mode: what your rivals own, and how far you are from the top of your league.

Most managers care more about one classic league than about overall rank. The players that
matter there are the ones your rivals field: owning a player every rival owns protects you, and
a player none of them owns is where you gain or lose ground. This reads the league's public
standings and each rival's public picks at the last deadline (the latest FPL shows), and gives:

* `owned` / `eo`: percent of rivals with the player, and effective ownership counting the
  multiplier (captain 2, triple captain 3, bench 0), as fractions for the planner;
* where you stand: your rank and points, and the points of the manager you are chasing (the
  leader, or second place when you lead).

The planner then uses these in place of the top-10k sample (`data.ownership`), with the same
rank-aware objective and captain rule as rank-target mode.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from fpl_agent.solver.rank_target import LAST_GW, Chase

log = logging.getLogger(__name__)

MAX_RIVALS = 50  # rivals read per league (the top of the standings); keeps FPL calls bounded
PAGE_SIZE = 50


class LeagueUnavailable(RuntimeError):
    """The league cannot be read (message is user-facing)."""


@dataclass(frozen=True)
class LeagueChase(Chase):
    """Chasing the top of a mini-league instead of an overall rank."""

    league: str = ""
    size: int = 0

    def note(self) -> str:
        where = f"{self.league}: " if self.league else ""
        pos = f"{self.rank} of {self.size}" if self.rank else "unranked"
        if not self.behind:
            return (f"{where}you lead ({pos}) by {-self.gap} points over second place; "
                    "playing it safe against your rivals' picks")  # fmt: skip
        slack = self.captain_slack
        return (f"{where}{pos}, {self.gap} points behind the leader ({self.per_week:.1f} a week "
                f"over {self.weeks_left} gameweeks); the captain is the least-captained option "
                f"among your rivals within {slack:.1f} expected points of the best")  # fmt: skip


@dataclass
class LeagueField:
    league_id: int
    name: str
    size: int
    rivals: int  # rivals whose picks were read
    owned: dict[int, float] = field(default_factory=dict)  # FPL id -> percent of rivals
    eo: dict[int, float] = field(default_factory=dict)  # FPL id -> effective ownership, 1.0=100%
    me_rank: int | None = None
    me_points: int | None = None
    chase_points: int | None = None  # leader (or second place when you lead)

    def chase(self, next_gw: int) -> LeagueChase | None:
        if self.me_points is None or self.chase_points is None:
            return None
        return LeagueChase(target=1, rank=self.me_rank, points=self.me_points,
                           target_points=self.chase_points,
                           weeks_left=LAST_GW - next_gw + 1, league=self.name,
                           size=self.size)  # fmt: skip

    def as_dict(self) -> dict:
        return {"league_id": self.league_id, "name": self.name, "size": self.size,
                "rivals_read": self.rivals, "your_rank": self.me_rank,
                "your_points": self.me_points, "chasing_points": self.chase_points}  # fmt: skip


def league_field(standings_page, picks, league_id: int, gw: int, me: int,
                 max_rivals: int = MAX_RIVALS) -> LeagueField:  # fmt: skip
    """Read a classic league. `standings_page(league_id, page) -> dict` and
    `picks(entry, gw) -> dict` are the public FPL responses (through any cache). `gw` is the
    last deadline's gameweek, whose picks are public."""
    rows: list[dict] = []
    name, page, complete = "", 1, False
    while len(rows) < max_rivals + 1:
        body = standings_page(league_id, page)
        name = name or (body.get("league") or {}).get("name", "")
        st = body.get("standings") or {}
        rows += st.get("results") or []
        if not st.get("has_next"):
            complete = True
            break
        page += 1
    if not rows:
        raise LeagueUnavailable(f"League {league_id} has no public standings.")
    rows.sort(key=lambda r: r.get("rank") or r.get("rank_sort") or 10**9)
    mine = next((r for r in rows if r.get("entry") == me), None)
    if mine is None and complete:
        raise LeagueUnavailable("This team is not in that league.")
    size = len(rows)  # the top of a very large league only; see `rivals`
    rivals = [r for r in rows if r.get("entry") != me][:max_rivals]
    owned: dict[int, int] = {}
    eo: dict[int, int] = {}
    n = 0
    for r in rivals:
        try:
            ps = picks(r["entry"], gw).get("picks", [])
        except Exception as exc:  # noqa: BLE001  (one unreadable rival is skipped)
            log.warning("league %s: picks for %s unreadable: %s", league_id, r["entry"],
                        type(exc).__name__)  # fmt: skip
            continue
        if len(ps) != 15:
            continue
        n += 1
        for p in ps:
            owned[p["element"]] = owned.get(p["element"], 0) + 1
            eo[p["element"]] = eo.get(p["element"], 0) + int(p.get("multiplier", 1))
    if not n:
        raise LeagueUnavailable("None of the rivals' squads could be read.")
    lf = LeagueField(league_id, name, size, n,
                     owned={k: 100.0 * v / n for k, v in owned.items()},
                     eo={k: eo[k] / n for k in eo})  # fmt: skip
    if mine is not None:
        lf.me_rank, lf.me_points = mine.get("rank"), int(mine.get("total") or 0)
        others = [int(r.get("total") or 0) for r in rows if r.get("entry") != me]
        if others:
            lf.chase_points = max(others)
    return lf


__all__ = ["LeagueChase", "LeagueField", "LeagueUnavailable", "league_field", "MAX_RIVALS"]
