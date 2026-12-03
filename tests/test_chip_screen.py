"""Screening the chip search: a scenario is skipped only when a proven ceiling on its gain is
below the chip's threshold, so the decision is the same as the full search; it only saves solves."""

import time
from dataclasses import replace

import pytest

from fpl_agent.solver import chips as ch
from fpl_agent.solver.decide import decide
from fpl_agent.solver.inputs import build_candidates, prune
from fpl_agent.solver.planner import PlanInput, solve_plan
from tests.test_decide import CFG, RULES, make_pool, projection, state_for

FULL = ch.ChipConfig(n_worlds=60, scenario_time_limit=30, screen=False)
SCREENED = replace(FULL, screen=True)


def _key(d):
    return (d.chip, d.action, tuple(sorted(d.transfers_in)), tuple(sorted(d.transfers_out)),
            d.captain, tuple(sorted(d.xi)), tuple(sorted(d.chip_report["held"])))  # fmt: skip


@pytest.mark.parametrize("seed", [11, 12, 13, 14])
def test_screening_never_changes_the_decision(seed):
    proj, cands = projection(seed)
    st = state_for(cands, bank=60)
    full = decide(st, proj, RULES, cfg=CFG, chip_cfg=FULL)
    fast = decide(st, proj, RULES, cfg=CFG, chip_cfg=SCREENED)
    assert _key(full) == _key(fast)
    solved = {(s["chip"], s["gw"]): s for s in full.chip_report["scenarios"] if s["ok"]}
    for s in fast.chip_report["scenarios"]:
        if s.get("screened"):  # the ceiling really is above what the full search found
            assert s["gain"] + 1e-6 >= solved[(s["chip"], s["gw"])]["gain"]


def test_a_standout_triple_captain_week_is_never_screened():
    cands = make_pool(5, horizon=3)
    star = max(range(len(cands)), key=lambda i: sum(cands[i].xp))
    proj, cands = projection(5, boost={(star, 2): 14.0}, spread=0.8)
    st = state_for(cands, bank=200, chips_used=[("wildcard", 3), ("freehit", 4), ("bboost", 5)])
    d = decide(st, proj, RULES, cfg=CFG, chip_cfg=SCREENED)
    tc = {s["gw"]: s for s in d.chip_report["scenarios"] if s["chip"] == "3xc"}
    assert not tc[12].get("screened") and tc[12]["ok"]


def test_bounds_hold_and_must_use_chips_are_never_screened():
    proj, cands = projection(16)
    st = state_for(cands, bank=40)
    base = PlanInput(gws=list(proj.gws), squad=st.squad, bank=st.bank, free_transfers=1,
                     candidates=prune(build_candidates(proj, st.squad), st.squad))  # fmt: skip
    plan = solve_plan(base, CFG)
    value = sum(p.sell_price for p in st.squad) + st.bank
    for chip in ("3xc", "freehit"):
        for t, gw in enumerate(base.gws):
            ub = ch.upper_bound(chip, t, base, plan, CFG, value)
            got = ch.scenario(base, chip, gw, CFG, base.candidates, value)
            gain = ch._gain(chip, got, plan, t, CFG)
            assert gain <= ub + 1e-6, (chip, gw, gain, ub)
    assert ch.upper_bound("wildcard", 0, base, plan, CFG, value) is None
    assert ch.upper_bound("bboost", 0, base, plan, CFG, value) is None
    out = ch.search(base, proj, RULES, {"3xc": (10, 12)}, value, CFG, SCREENED)
    assert not any(s.screened for s in out.scenarios)  # the window closes in the horizon


def test_screening_saves_solves():
    proj, cands = projection(17)
    st = state_for(cands, bank=60)
    t0 = time.time()
    full = decide(st, proj, RULES, cfg=CFG, chip_cfg=FULL)
    t_full = time.time() - t0
    t0 = time.time()
    fast = decide(st, proj, RULES, cfg=CFG, chip_cfg=SCREENED)
    t_fast = time.time() - t0
    n_screened = sum(1 for s in fast.chip_report["scenarios"] if s.get("screened"))
    assert _key(full) == _key(fast)
    assert n_screened == 0 or t_fast <= t_full * 1.2
