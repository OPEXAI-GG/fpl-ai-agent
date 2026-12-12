"""Chip scenario search with sensitivity gates.

A chip is a one-off, so the question is *when*, not just *whether*: we solve one plan per
(chip, gameweek) scenario plus a no-chip baseline, then judge each scenario twice:

* on expected points (planner objective, which includes the future value of the squad), and
* on the sampled worlds: how often does the chip plan actually score more than the baseline?
  A Wildcard must win at least `wildcard_win_share` of the worlds, so it is never played on the
  strength of an average that a handful of lucky outcomes produced.

A chip is played now only if now is the best moment (no later gameweek in the horizon is better by
more than `hold_margin`) and the gain clears the chip's hold threshold. A window that closes
inside the horizon makes the chip must-use: the best remaining moment is taken even below the
threshold, because an unused chip is worth nothing.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace

import numpy as np

from fpl_agent.model.project import Projection
from fpl_agent.rules import Rules
from fpl_agent.rules.engine import auto_sub, effective_captain
from fpl_agent.solver.mip import SolveInfo
from fpl_agent.solver.planner import (
    Candidate,
    Plan,
    PlanInput,
    PlannerConfig,
    free_hit_team,
    solve_plan,
)
from fpl_agent.solver.planner import _free_hit_solve as _fh_solve

MIN_GAIN = {
    "wildcard": 6.0,
    "freehit": 8.0,
    "bboost": 14.0,
    "3xc": 8.0,
}  # expected points over baseline; bboost and 3xc set by season replays
MIN_WIN = {"wildcard": 0.70, "freehit": 0.55, "bboost": 0.55, "3xc": 0.50}


@dataclass(frozen=True)
class ChipConfig:
    hold_margin: float = 1.0  # a later week must beat now by this much to make us wait
    n_worlds: int = 1000
    min_gain: dict = field(default_factory=lambda: dict(MIN_GAIN))
    min_win: dict = field(default_factory=lambda: dict(MIN_WIN))
    # long enough to prove each chip week optimal on a real squad (about a minute each in Dec
    # 2026); a limit that stops the solve is still reported with its bound
    scenario_time_limit: float = 600.0
    # skip a scenario whose proven upper bound cannot reach the chip's threshold (never for a
    # must-use chip); the decision is unchanged, only the solves that could not matter are saved
    screen: bool = True


@dataclass
class Scenario:
    chip: str | None
    gw: int | None
    plan: Plan
    gain: float = 0.0  # planner objective minus the baseline's
    win_share: float = 1.0  # fraction of sampled worlds where it beats the baseline
    realized_gain: float = 0.0  # mean sampled-world difference
    ok: bool = True
    note: str = ""
    optimal: bool = True  # False: the time limit stopped the solve before optimality was proven
    max_gain: float | None = None  # proven upper bound of `gain` (None: no bound reported)
    screened: bool = False  # not solved: its upper bound is below the threshold


@dataclass
class ChipDecision:
    baseline: Scenario
    scenarios: list[Scenario]
    chosen: Scenario  # the plan to follow (baseline when no chip is played now)
    play_now: str | None
    held: dict[str, str]  # chip -> why it was kept


def score_plan(plan: Plan, proj: Projection, rules: Rules, worlds: np.ndarray) -> np.ndarray:
    """Realised points of a plan in each sampled world (auto-subs, captain cover, hits)."""
    pos = dict(zip(proj.meta["player_id"], proj.meta["position"], strict=True))
    rows = {pid: i for i, pid in enumerate(proj.player_ids)}
    total = np.zeros(len(worlds))
    gidx = {gw: i for i, gw in enumerate(proj.gws)}
    for wk in plan.weeks:
        g = gidx[wk.gw]
        for n, s in enumerate(worlds):
            pts = {pid: float(proj.points[rows[pid], g, s]) for pid in wk.squad if pid in rows}
            mins = {pid: int(proj.minutes[rows[pid], g, s]) for pid in wk.squad if pid in rows}
            final = auto_sub(wk.xi, wk.bench, mins, pos, rules)
            cap = effective_captain(wk.captain, wk.vice, mins)
            mult = 3 if wk.chip == "3xc" else 2
            v = sum(pts.get(p, 0.0) for p in final)
            if cap is not None:
                v += (mult - 1) * pts.get(cap, 0.0)
            if wk.chip == "bboost":
                v += sum(pts.get(p, 0.0) for p in wk.squad if p not in final)
            total[n] += v - 4 * wk.hits
    return total


def _plan_input(base: PlanInput, chips: dict[int, str]) -> PlanInput:
    return replace(base, chips=chips)


def scenario(base: PlanInput, chip: str, gw: int, cfg: PlannerConfig,
             cands: list[Candidate], squad_value: int) -> Plan:  # fmt: skip
    pi = _plan_input(base, {gw: chip})
    if chip == "freehit":
        t = base.gws.index(gw)
        how: list = []
        val, wk = free_hit_team(cands, t, gw, squad_value, cfg, info=how,
                                no_start=base.no_start if t == 0 else frozenset())  # fmt: skip
        pi = replace(pi, free_hit_values={gw: val})
        plan = solve_plan(pi, cfg)
        plan.weeks[t] = wk
        if how and how[0] is not None and not how[0].optimal and plan.solve is not None:
            # the Free Hit team itself is unproven: its value, and so the plan's bound, may be low
            plan.solve = SolveInfo(False, how[0].status, "free hit team: " + how[0].message,
                                   plan.solve.gap, None)  # fmt: skip
        return plan
    return solve_plan(pi, cfg)


def search(base: PlanInput, proj: Projection, rules: Rules, available: dict[str, tuple[int, int]],
           squad_value: int, cfg: PlannerConfig | None = None,
           chip_cfg: ChipConfig | None = None) -> ChipDecision:  # fmt: skip
    cfg = cfg or PlannerConfig()
    cc = chip_cfg or ChipConfig()
    scfg = replace(cfg, time_limit=cc.scenario_time_limit)
    rng = np.random.default_rng(0)
    worlds = rng.choice(proj.points.shape[2], size=min(cc.n_worlds, proj.points.shape[2]),
                        replace=False)  # fmt: skip
    base_plan = solve_plan(replace(base, chips={}), cfg)
    base_real = score_plan(base_plan, proj, rules, worlds)
    baseline = Scenario(None, None, base_plan)
    out: list[Scenario] = []
    horizon_end = base.gws[-1]
    for chip, (lo, hi) in available.items():
        need = 0.0 if hi <= horizon_end else cc.min_gain[chip]
        for gw in base.gws:
            if not lo <= gw <= hi:
                continue
            if cc.screen and need > 0:
                ub = upper_bound(chip, base.gws.index(gw), base, base_plan, scfg, squad_value)
                if ub is not None and ub < need:
                    out.append(Scenario(chip, gw, base_plan, gain=ub, win_share=0.0, ok=False,
                                        note=f"screened: at most {ub:+.1f}", max_gain=ub,
                                        screened=True))  # fmt: skip
                    continue
            try:
                plan = scenario(base, chip, gw, scfg, base.candidates, squad_value)
            except Exception as exc:  # noqa: BLE001 - an infeasible scenario is just not an option
                out.append(Scenario(chip, gw, base_plan, ok=False, note=f"unsolved: {exc}"))
                continue
            real = score_plan(plan, proj, rules, worlds)
            gain = _gain(chip, plan, base_plan, base.gws.index(gw), cfg)
            how = plan.solve
            optimal = how is None or how.optimal
            bound = None if how is None or how.bound is None else how.bound - base_plan.objective
            sc = Scenario(chip, gw, plan, gain=gain,
                          win_share=float((real > base_real).mean()),
                          realized_gain=float((real - base_real).mean()),
                          optimal=optimal, max_gain=gain if optimal else bound)  # fmt: skip
            out.append(sc)
    return _decide(base, baseline, out, available, cc)


SCREEN_SLACK = 0.5  # points added to every bound: the baseline is solved to a relative gap


def upper_bound(chip: str, t: int, base: PlanInput, base_plan: Plan, cfg: PlannerConfig,
                squad_value: int) -> float | None:  # fmt: skip
    """A proven ceiling on a chip scenario's `gain` at week index `t`, or None when there is no
    cheap one (Wildcard, Bench Boost).

    * Triple Captain: the plan's objective is any legal plan's ordinary objective plus one more
      captain multiple, so the gain over the (optimal) baseline is at most the decayed expected
      points of the best player that week.
    * Free Hit: the gain is capped at that week's Free Hit team minus the baseline's week
      (`_gain`), and the team's own value is a one-week solve, far cheaper than the full plan.
    """
    slack = SCREEN_SLACK + cfg.gap * abs(base_plan.objective)
    if chip == "3xc":
        best = max((c.xp[t] for c in base.candidates), default=0.0)
        return cfg.decay**t * max(best, 0.0) + slack
    if chip == "freehit":
        fh_obj, *_ = _fh_solve(base.candidates, t, squad_value, cfg,
                               no_start=base.no_start if t == 0 else frozenset())  # fmt: skip
        was = base_plan.weeks[t]
        return fh_obj - (was.xp - was.hits * cfg.hit_cost) + slack
    return None


def _gain(chip: str, plan: Plan, base_plan: Plan, t: int, cfg: PlannerConfig) -> float:
    """The planner-objective gain of a chip scenario over the baseline.

    A Free Hit changes only its own week (the squad reverts after it), so its gain is capped at
    what that week gains over the baseline's week. The rest of the objective difference comes from
    re-solving the other weeks under a time limit, which is noise and once nearly burned the Free
    Hit for three points in an ordinary week.
    """
    gain = plan.objective - base_plan.objective
    if chip != "freehit":
        return gain
    was = base_plan.weeks[t]
    return min(gain, plan.weeks[t].xp - (was.xp - was.hits * cfg.hit_cost))


def _decide(base: PlanInput, baseline: Scenario, scenarios: list[Scenario],
            available: dict[str, tuple[int, int]], cc: ChipConfig) -> ChipDecision:  # fmt: skip
    held: dict[str, str] = {}
    now_gw = base.gws[0]
    horizon_end = base.gws[-1]
    best_now: Scenario | None = None
    for chip, (_, hi) in available.items():
        mine = [s for s in scenarios if s.chip == chip and s.ok]
        if not mine:
            cut = [s for s in scenarios if s.chip == chip and s.screened]
            held[chip] = (f"cannot reach the {cc.min_gain[chip]:.0f}-point threshold in the "
                          f"horizon (at most {max(s.gain for s in cut):+.1f})" if cut
                          else "no playable scenario in the horizon")  # fmt: skip
            continue
        must_use = hi <= horizon_end
        best = max(mine, key=lambda s: s.gain)
        now = next((s for s in mine if s.gw == now_gw), None)
        need = 0.0 if must_use else cc.min_gain[chip]
        if best.win_share < cc.min_win[chip] and not must_use:
            held[chip] = f"won only {best.win_share:.0%} of simulated worlds"
        elif best.gain < need:
            held[chip] = f"best gain {best.gain:+.1f} below the {need:.0f}-point threshold"
        elif now is None or (best.gw != now_gw and best.gain - now.gain > cc.hold_margin):
            held[chip] = f"better in GW{best.gw} ({best.gain:+.1f})"
        elif now.win_share < cc.min_win[chip] and not must_use:
            held[chip] = f"won only {now.win_share:.0%} of simulated worlds now"
        elif now.gain < need:
            held[chip] = f"gain now {now.gain:+.1f} below the {need:.0f}-point threshold"
        elif best_now is None or now.gain > best_now.gain:
            best_now = now
    _unproven(held, scenarios, available, horizon_end, cc)
    if best_now is None:
        return ChipDecision(baseline, scenarios, baseline, None, held)
    for s in scenarios:
        if s is not best_now and s.chip and s.gw == now_gw:
            held.setdefault(s.chip, "another chip is better this week")
    return ChipDecision(baseline, scenarios, best_now, best_now.chip, held)


def _unproven(held: dict[str, str], scenarios: list[Scenario],
              available: dict[str, tuple[int, int]], horizon_end: int,
              cc: ChipConfig) -> None:  # fmt: skip
    """Say when a hold rests on a scenario the solver did not finish: a timed-out scenario is
    only a lower bound, so a margin over it does not show the chip cannot win."""
    for chip, why in list(held.items()):
        need = 0.0 if available[chip][1] <= horizon_end else cc.min_gain[chip]
        open_ = [s for s in scenarios if s.chip == chip and s.ok and not s.optimal
                 and (s.max_gain is None or s.max_gain >= need)]  # fmt: skip
        if open_:
            held[chip] = why + "; not proven: " + ", ".join(
                f"GW{s.gw} hit the solver time limit (found {s.gain:+.1f}, "
                + ("no bound reported)" if s.max_gain is None
                   else f"could be up to {s.max_gain:+.1f})")
                for s in open_)  # fmt: skip
