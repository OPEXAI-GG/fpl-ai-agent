"""The website's quick checks on one team: "check my move" and squad alerts.

Both answer in seconds from what is already there (the shared forecast, the published data
revision and the team's public state), so they run inside the request instead of the job queue.
Neither changes anything at FPL.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fpl_agent import alerts
from fpl_agent.rules import Rules
from fpl_agent.solver import whatif
from fpl_agent.solver.inputs import to_canonical
from fpl_agent.team.merge import to_state
from fpl_agent.team.moves import MovesError, _find, parse_moves
from fpl_agent.web.forecasts import Shared
from fpl_agent.web.planning import PublicState

ALERT_HOURS = 48  # changes the alerts look back over on the website


def _maps(shared: Shared) -> tuple[dict[int, int], dict[int, int]]:
    pool = shared.pool.dropna(subset=["fpl_id", "player_id"])
    to_can = dict(zip(pool["fpl_id"].astype(int), pool["player_id"].astype(int), strict=True))
    return to_can, {v: k for k, v in to_can.items()}


def resolve(text: str, state: PublicState) -> list[tuple[int, int]]:
    """Typed moves ("Palmer > Wirtz, Konsa > Hill") as FPL ids, outs from the current squad."""
    b = state.bootstrap
    teams = {t["id"]: t["short_name"] for t in b["teams"]}
    squad = {int(p) for p in (state.team.squad.value or [])}
    out = []
    for a, c in parse_moves(text):
        o = _find(a, b["elements"], teams, squad)
        i = _find(c, b["elements"], teams, None)
        out.append((int(o["id"]), int(i["id"])))
    return out


def check(shared: Shared, state: PublicState, rules: Rules, text: str,
          n_worlds: int = whatif.WORLDS) -> dict:  # fmt: skip
    """Price the typed moves; raises whatif.MoveError / MovesError with a readable message."""
    moves = resolve(text, state)
    to_can, to_fpl = _maps(shared)
    missing = [f for pair in moves for f in pair if f not in to_can]
    if missing:
        raise whatif.MoveError("Some of those players have no forecast this week.")
    ft = state.team.ft_scenarios()[0]
    st = to_canonical(to_state(state.team, state.bootstrap, rules, ft), shared.pool)
    can = [(to_can[o], to_can[i]) for o, i in moves]
    res = whatif.check_moves(st, shared.proj, rules, can, n_worlds=n_worlds,
                             names=shared.names)  # fmt: skip
    d = res.as_dict()
    named = lambda pid: {"id": to_fpl.get(pid), "name": shared.names.get(pid, f"#{pid}")}  # noqa: E731
    d["moves"] = [{"out": named(o), "in": named(i)} for o, i in res.moves]
    d["plan_moves"] = [{"out": named(o), "in": named(i)} for o, i in res.plan_moves]
    d["free_transfers"] = ft
    d["forecast"] = {"key": shared.key, "cutoff": shared.manifest.get("cutoff")}
    return d


def squad_alerts(db, state: PublicState, season: int, now: datetime | None = None,
                 hours: float = ALERT_HOURS) -> dict:  # fmt: skip
    """Flag and price changes over the last `hours` for the team's public squad."""
    now = now or datetime.now(UTC)
    picks = state.picks.get("picks") or []
    squad = {int(p) for p in (state.team.squad.value or [])}
    xi = [p["element"] for p in picks if p["position"] <= 11 and p["element"] in squad]
    bench = [p["element"] for p in picks if p["position"] > 11 and p["element"] in squad]
    xi += [p for p in squad if p not in xi and p not in bench]  # bought since the deadline
    cap = next((p["element"] for p in picks if p.get("is_captain")), None)
    vice = next((p["element"] for p in picks if p.get("is_vice_captain")), None)
    n_obs = db.con.execute("SELECT count(DISTINCT observed_at) FROM fpl_observations WHERE "
                           "season = ?", [season]).fetchone()[0]  # fmt: skip
    if n_obs < 2:
        return {"available": False, "alerts": [],
                "reason": "Alerts start once FPL is observed twice in this data."}  # fmt: skip
    found = alerts.changes(db, season, now - timedelta(hours=hours), now)
    got = alerts.for_squad(found, xi, bench, cap, vice)
    names = {e["id"]: e["web_name"] for e in state.bootstrap.get("elements", [])}
    return {"available": True, "hours": hours, "alerts": [
        {"severity": a.severity, "player": {"id": a.fpl_id, "name": names.get(a.fpl_id)},
         "role": a.role, "what": a.what} for a in got]}  # fmt: skip


__all__ = ["check", "resolve", "squad_alerts", "MovesError"]
