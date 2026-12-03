""" "Check my move": price a transfer the manager has in mind against rolling and against the plan.

The manager names this week's moves (player out, player in). The planner then solves the horizon
three times on the same forecast and inputs:

* **your move**: those moves forced into the first week, nothing else added that week, and the
  rest of the horizon (later transfers, XI, captain) left to the planner;
* **roll**: no transfer this week;
* **the plan**: the planner's own choice of first-week moves.

All three are scored in the same simulated worlds (auto-subs, captain cover, hits), so the answer
is a distribution, not one number: the mean gain over rolling and over the plan, the 10th to 90th
percentile, and how often your move comes out ahead. No chip is played in any of the three, so a
check takes seconds (the three solves run in parallel) rather than the chip search's minutes.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace

import numpy as np

from fpl_agent.data.entry import SquadState
from fpl_agent.model.project import Projection
from fpl_agent.rules import Rules
from fpl_agent.solver import chips as chips_mod
from fpl_agent.solver.inputs import build_candidates, prune, unstartable
from fpl_agent.solver.mip import Infeasible
from fpl_agent.solver.planner import Plan, PlanInput, PlannerConfig, solve_plan

MAX_MOVES = 5
WORLDS = 400


class MoveError(ValueError):
    """The moves cannot be checked as given (message is user-facing)."""


@dataclass
class Gain:
    mean: float
    p10: float
    p90: float
    win: float  # share of worlds where your move scores more

    def row(self) -> dict:
        return {"mean": round(self.mean, 2), "p10": round(self.p10, 2),
                "p90": round(self.p90, 2), "win": round(self.win, 3)}  # fmt: skip


@dataclass
class MoveCheck:
    moves: list[tuple[int, int]]
    hits: int
    this_week_xp: float  # expected points this gameweek with your moves (hits not deducted)
    horizon_xp: float  # mean realised points over the horizon in the worlds (hits deducted)
    vs_roll: Gain
    vs_plan: Gain
    plan_moves: list[tuple[int, int]]
    worlds: int
    gws: list[int]
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {"moves": [list(m) for m in self.moves], "hits": self.hits,
                "this_week_xp": round(self.this_week_xp, 2),
                "horizon_points": round(self.horizon_xp, 2),
                "vs_roll": self.vs_roll.row(), "vs_plan": self.vs_plan.row(),
                "plan_moves": [list(m) for m in self.plan_moves], "worlds": self.worlds,
                "gameweeks": self.gws, "notes": self.notes,
                "verdict": verdict(self)}  # fmt: skip


def verdict(c: MoveCheck) -> str:
    r, p = c.vs_roll, c.vs_plan
    if not c.plan_moves and p.mean > -0.05:
        head = "This is as good as the plan, which is to roll."
    elif abs(p.mean) < 0.1 and p.win >= 0.45:
        head = "About as good as the plan's own move."
    elif p.mean < 0:
        head = f"The plan's move is better by {-p.mean:.1f} points on average."
    else:
        head = f"Better than the plan's move by {p.mean:.1f} points on average."
    tail = (f" Against rolling: {r.mean:+.1f} points ({r.p10:+.1f} to {r.p90:+.1f} in 8 of 10 "
            f"simulated outcomes), ahead in {r.win:.0%} of them.")  # fmt: skip
    if c.hits:
        tail += f" Includes a {4 * c.hits}-point hit."
    return head + tail


def _gain(a: np.ndarray, b: np.ndarray) -> Gain:
    d = a - b
    q10, q90 = np.quantile(d, [0.1, 0.9])
    return Gain(float(d.mean()), float(q10), float(q90), float((d > 0).mean()))


def _pairs(plan: Plan) -> list[tuple[int, int]]:
    w = plan.first
    return list(zip(w.transfers_out, w.transfers_in, strict=False))


def base_input(state: SquadState, proj: Projection, extra: set[int]) -> PlanInput:
    """The plan input for the squad as it stands, with the players to buy kept as candidates."""
    allc = build_candidates(proj, state.squad)
    cands = prune(allc, state.squad)
    have = {c.player_id for c in cands}
    cands += [c for c in allc if c.player_id in extra and c.player_id not in have]
    ft = state.free_transfers
    if state.remaining_free_transfers is not None:
        ft = max(0, int(state.remaining_free_transfers))
    elif state.already_transferred and not state.wildcard_active:
        ft = max(0, ft - state.already_transferred)
    return PlanInput(gws=list(proj.gws), squad=state.squad, bank=state.bank, free_transfers=ft,
                     candidates=cands,
                     no_start=unstartable(proj, [c.player_id for c in cands]))  # fmt: skip


def check_moves(state: SquadState, proj: Projection, rules: Rules,
                moves: list[tuple[int, int]], cfg: PlannerConfig | None = None,
                n_worlds: int = WORLDS, seed: int = 0,
                names: dict[int, str] | None = None) -> MoveCheck:  # fmt: skip
    """Price `moves` (canonical player ids, (out, in) pairs) for the coming gameweek."""
    names = names or {}
    cfg = cfg or PlannerConfig()
    if not moves:
        raise MoveError("Name at least one move, for example: Palmer > Wirtz.")
    if len(moves) > MAX_MOVES:
        raise MoveError(f"At most {MAX_MOVES} moves can be checked at once.")
    nm = lambda p: names.get(p, f"#{p}")  # noqa: E731
    squad = {p.player_id: p for p in state.squad}
    pos = dict(zip(proj.meta["player_id"].astype(int), proj.meta["position"], strict=True))
    outs, ins = [o for o, _ in moves], [i for _, i in moves]
    if len(set(outs)) != len(outs) or len(set(ins)) != len(ins):
        raise MoveError("Each player can appear only once in the moves.")
    for o, i in moves:
        if o not in squad:
            raise MoveError(f"{nm(o)} is not in your squad.")
        if i in squad:
            raise MoveError(f"{nm(i)} is already in your squad.")
        if i not in pos:
            raise MoveError(f"{nm(i)} has no forecast for these gameweeks.")
        if pos[i] != squad[o].position:
            raise MoveError(f"{nm(o)} ({squad[o].position}) can only be replaced by a "
                            f"{squad[o].position}, not {nm(i)} ({pos[i]}).")  # fmt: skip
    if state.wildcard_active:
        raise MoveError("A Wildcard is active this week: every change is free, so use the plan.")
    base = base_input(state, proj, set(ins))
    buyable = {c.player_id for c in base.candidates}
    for i in ins:
        if i not in buyable:
            raise MoveError(f"{nm(i)} is flagged as unavailable, so the plan cannot buy him.")
    plain = replace(base, chips={}, free_hit_values={})
    gw0 = base.gws[0]
    jobs = [replace(plain, forced_in=frozenset(ins), forced_out=frozenset(outs),
                    first_transfers=len(moves)),
            replace(plain, no_transfer_gws=frozenset({gw0})), plain]  # fmt: skip
    # The three solves are independent and HiGHS releases the GIL: run them side by side, which
    # halves the wait on the website (about 36 s to 17 s on a real squad, 8 gameweeks).
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = [pool.submit(solve_plan, j, cfg) for j in jobs]
        try:
            mine = futures[0].result()
        except Infeasible as exc:
            raise MoveError("These moves do not fit: check the money in the bank and the limit "
                            "of three players per club.") from exc  # fmt: skip
        roll, best = futures[1].result(), futures[2].result()
    rng = np.random.default_rng(seed)
    n = proj.points.shape[2]
    worlds = rng.choice(n, size=min(n_worlds, n), replace=False)
    s_mine = chips_mod.score_plan(mine, proj, rules, worlds)
    s_roll = chips_mod.score_plan(roll, proj, rules, worlds)
    s_best = chips_mod.score_plan(best, proj, rules, worlds)
    notes = []
    if mine.first.hits:
        notes.append(f"{len(moves)} moves with {base.free_transfers} free transfer(s): "
                     f"{mine.first.hits} hit(s) of 4 points")  # fmt: skip
    benched = [i for i in ins if i not in mine.first.xi]
    if benched:
        notes.append("would start on your bench this week: " + ", ".join(map(nm, benched)))
    return MoveCheck(
        moves=list(moves), hits=mine.first.hits, this_week_xp=mine.first.xp,
        horizon_xp=float(s_mine.mean()), vs_roll=_gain(s_mine, s_roll),
        vs_plan=_gain(s_mine, s_best), plan_moves=_pairs(best), worlds=len(worlds),
        gws=list(proj.gws), notes=notes,
    )  # fmt: skip


__all__ = ["MoveCheck", "MoveError", "check_moves", "verdict"]
