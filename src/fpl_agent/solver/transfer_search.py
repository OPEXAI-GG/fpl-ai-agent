"""Exhaustive transfer search for the coming gameweek: every legal single and double transfer.

The planner (a MILP over the whole horizon) already finds the best plan it can see, but only
among a shortlist of candidates per position (`inputs.prune`) and with its own weights. This
search is the independent cross-check:

1. **Screen.** Every legal single transfer and every legal pair of transfers (same position, within
   the bank, at most three players per club, buyable players only, with no shortlist) is scored
   by the squad's discounted horizon value: each gameweek's best formation-legal XI by expected
   points plus the captain, with the planner's decay. Vectorised: a few hundred thousand pairs
   take a minute or two.
2. **Check.** The best single and double transfers are then priced the way "Check my move" does
   (`whatif.check_moves`): the rest of the horizon is re-planned around them, and they are scored
   against rolling and against the plan in the same simulated worlds, hits included.

The result is evidence for the report. It does not override the plan, which keeps its
robustness gates: a move the search ranks above the plan's is named in a warning.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass, field, replace

import numpy as np

from fpl_agent.data.entry import SquadState
from fpl_agent.model.project import Projection
from fpl_agent.rules import Rules
from fpl_agent.solver import whatif
from fpl_agent.solver.inputs import build_candidates, prune
from fpl_agent.solver.planner import PlannerConfig

GROUPS = ("GKP", "DEF", "MID", "FWD")
CHECK_SINGLES = 5
CHECK_DOUBLES = 5
CHECK_WORLDS = 1000


@dataclass
class SearchResult:
    singles: int  # legal single transfers screened
    doubles: int  # legal double transfers screened
    screened_in: int  # buyable players considered (no shortlist)
    shortlist: int  # players the planner's own search sees
    top_singles: list[dict] = field(default_factory=list)
    top_doubles: list[dict] = field(default_factory=list)
    checks: list[dict] = field(default_factory=list)  # simulated checks of the best moves
    better_than_plan: list[dict] = field(default_factory=list)


def _values(xp: np.ndarray, pos: np.ndarray, decay: np.ndarray) -> np.ndarray:
    """Discounted horizon value of squads: xp is (N, 15, G) expected points, pos (15,) the
    position of each slot (the same in every squad: transfers keep positions)."""
    sl = {k: np.flatnonzero(pos == k) for k in GROUPS}
    gk = xp[:, sl["GKP"], :].max(axis=1)
    d = -np.sort(-xp[:, sl["DEF"], :], axis=1)
    m = -np.sort(-xp[:, sl["MID"], :], axis=1)
    f = -np.sort(-xp[:, sl["FWD"], :], axis=1)
    base = d[:, :3].sum(axis=1) + m[:, :2].sum(axis=1) + f[:, :1].sum(axis=1)
    rest = np.concatenate([d[:, 3:], m[:, 2:], f[:, 1:]], axis=1)
    rest = -np.sort(-rest, axis=1)[:, :4].sum(axis=1)
    captain = np.maximum.reduce([gk, d[:, 0], m[:, 0], f[:, 0]])
    return ((gk + base + rest + captain) * decay).sum(axis=1)


def search(state: SquadState, proj: Projection, rules: Rules, cfg: PlannerConfig | None = None,
           names: dict[int, str] | None = None, plan_moves: list[tuple[int, int]] | None = None,
           n_singles: int = CHECK_SINGLES, n_doubles: int = CHECK_DOUBLES,
           n_worlds: int = CHECK_WORLDS, club_limit: int = 3) -> SearchResult:  # fmt: skip
    """Screen every legal single and double transfer, then check the best in simulated worlds.
    `plan_moves` are the plan's own (out, in) moves this week, to say whether anything beat
    them."""
    cfg = cfg or PlannerConfig()
    names = names or {}
    nm = lambda p: names.get(p, f"#{p}")  # noqa: E731
    cands = build_candidates(proj, state.squad)
    short = {c.player_id for c in prune(cands, state.squad)}
    squad = [p.player_id for p in state.squad]
    sell = {p.player_id: p.sell_price for p in state.squad}
    team = {p.player_id: p.team_id for p in state.squad}
    pos = np.array([p.position for p in state.squad])
    xp_of = {c.player_id: np.asarray(c.xp, float) for c in cands}
    for p in squad:
        xp_of.setdefault(p, np.zeros(len(proj.gws)))
    buy = [c for c in cands if c.player_id not in squad]
    by_pos = {k: [c for c in buy if c.position == k] for k in GROUPS}
    decay = np.array([cfg.decay**k for k in range(len(proj.gws))])
    base_xp = np.stack([xp_of[p] for p in squad])  # (15, G)
    base_value = float(_values(base_xp[None], pos, decay)[0])
    clubs = {}
    for p in squad:
        clubs[team[p]] = clubs.get(team[p], 0) + 1

    def club_ok(out: tuple[int, ...], ins) -> bool:
        c = dict(clubs)
        for o in out:
            c[team[o]] -= 1
        for i in ins:
            c[i.team_id] = c.get(i.team_id, 0) + 1
        return max(c.values()) <= club_limit

    singles = []
    for j, o in enumerate(squad):
        opts = [i for i in by_pos[pos[j]] if i.price - sell[o] <= state.bank and club_ok((o,), [i])]
        if not opts:
            continue
        xp = np.repeat(base_xp[None], len(opts), axis=0)
        xp[:, j, :] = np.stack([xp_of[i.player_id] for i in opts])
        gain = _values(xp, pos, decay) - base_value
        singles += [
            (float(g), ((o, i.player_id),), i.price - sell[o])
            for g, i in zip(gain, opts, strict=True)
        ]

    doubles, n2 = [], 0
    for (j1, o1), (j2, o2) in itertools.combinations(enumerate(squad), 2):
        pairs = [(a, b) for a in by_pos[pos[j1]] for b in by_pos[pos[j2]]
                 if a.player_id != b.player_id
                 and a.price + b.price - sell[o1] - sell[o2] <= state.bank]  # fmt: skip
        pairs = [(a, b) for a, b in pairs if club_ok((o1, o2), [a, b])]
        if not pairs:
            continue
        if pos[j1] == pos[j2]:  # (a for o1, b for o2) and (b for o1, a for o2) are one move set
            pairs = [(a, b) for a, b in pairs if a.player_id < b.player_id]
        n2 += len(pairs)
        xp = np.repeat(base_xp[None], len(pairs), axis=0)
        xp[:, j1, :] = np.stack([xp_of[a.player_id] for a, _ in pairs])
        xp[:, j2, :] = np.stack([xp_of[b.player_id] for _, b in pairs])
        gain = _values(xp, pos, decay) - base_value
        best = np.argsort(-gain)[:50]  # only the best of each pair of outgoing players is kept
        doubles += [(float(gain[k]), ((o1, pairs[k][0].player_id), (o2, pairs[k][1].player_id)),
                     pairs[k][0].price + pairs[k][1].price - sell[o1] - sell[o2])
                    for k in best]  # fmt: skip
    singles.sort(key=lambda r: -r[0])
    doubles.sort(key=lambda r: -r[0])

    def row(r) -> dict:
        return {
            "screen_gain": round(r[0], 2),
            "spend": r[2],
            "moves": [f"{nm(o)} > {nm(i)}" for o, i in r[1]],
            "outside_shortlist": [nm(i) for _, i in r[1] if i not in short],
        }

    res = SearchResult(singles=len(singles), doubles=n2, screened_in=len(buy),
                       shortlist=len(short - set(squad)),
                       top_singles=[row(r) for r in singles[:10]],
                       top_doubles=[row(r) for r in doubles[:10]])  # fmt: skip
    plan_set = frozenset(plan_moves or [])
    for r in singles[:n_singles] + doubles[:n_doubles]:
        moves = list(r[1])
        try:
            c = whatif.check_moves(replace(state, remaining_free_transfers=None), proj, rules,
                                   moves, cfg=cfg, n_worlds=n_worlds, names=names)  # fmt: skip
        except whatif.MoveError as exc:
            res.checks.append({**row(r), "error": str(exc)})
            continue
        out = {**row(r), "hits": c.hits, "this_week_xp": round(c.this_week_xp, 2),
               "vs_roll": c.vs_roll.row(), "vs_plan": c.vs_plan.row(),
               "is_plan": frozenset(moves) == plan_set}  # fmt: skip
        res.checks.append(out)
        if not out["is_plan"] and c.vs_plan.mean > 0.5 and c.vs_plan.win > 0.5:
            res.better_than_plan.append(out)
    res.checks.sort(key=lambda r: -(r.get("vs_roll") or {"mean": -1e9})["mean"])
    return res


def report_lines(res: SearchResult, chip: str | None = None) -> list[str]:
    """The search, for the weekly report. With `chip` (the plan plays one this week) the moves
    are the alternative for keeping the chip."""
    lines = [
        f"transfer search: {res.singles:,} legal single and {res.doubles:,} legal double "
        f"transfers screened over {res.screened_in} buyable players (the planner's shortlist "
        f"has {res.shortlist}); the best {len(res.checks)} checked in simulated worlds"
        + (f" (if you keep the {chip} instead)" if chip else "")
        + ":"
    ]
    for c in res.checks[:6]:
        if "error" in c:
            lines.append(f"  {', '.join(c['moves'])}: {c['error']}")
            continue
        r = c["vs_roll"]
        tag = " (the plan's moves)" if c["is_plan"] else ""
        hits = f", {c['hits']} hit(s)" if c["hits"] else ""
        lines.append(f"  {', '.join(c['moves'])}{tag}: {r['mean']:+.1f} vs rolling over the "
                     f"horizon, ahead in {r['win']:.0%} of worlds{hits}")  # fmt: skip
    for c in res.better_than_plan:
        why = ("the plan plays a chip" if chip else
               "the plan's robustness rules kept its own choice")  # fmt: skip
        v = c["vs_plan"]
        lines.append(f"  note: {', '.join(c['moves'])} beats the planner's own best move by "
                     f"{v['mean']:+.1f} ({v['win']:.0%} of worlds); {why}")  # fmt: skip
    missed = sorted({p for c in res.top_singles + res.top_doubles for p in c["outside_shortlist"]})
    if missed:
        lines.append("  outside the planner's shortlist but in the top screened moves: "
                     + ", ".join(missed))  # fmt: skip
    return lines
