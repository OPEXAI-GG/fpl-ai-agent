"""Exhaustive transfer search: every legal single and double transfer is screened (bank, club
limit, positions), the ranking matches a direct computation, and the best are checked in worlds."""

import itertools

import numpy as np
import pytest

from fpl_agent.solver import transfer_search as ts
from fpl_agent.solver.inputs import build_candidates
from tests.test_decide import CFG, RULES, projection, state_for


@pytest.fixture(scope="module")
def world():
    proj, cands = projection(5)
    st = state_for(cands, bank=15, ft=1)
    return proj, st


def _legal(st, cands, outs, ins):
    sell = {p.player_id: p.sell_price for p in st.squad}
    clubs: dict[int, int] = {}
    for p in st.squad:
        if p.player_id not in outs:
            clubs[p.team_id] = clubs.get(p.team_id, 0) + 1
    for c in ins:
        clubs[c.team_id] = clubs.get(c.team_id, 0) + 1
    return sum(c.price for c in ins) - sum(sell[o] for o in outs) <= st.bank and max(
        clubs.values()) <= 3  # fmt: skip


def test_every_legal_single_and_double_is_counted(world):
    proj, st = world
    res = ts.search(st, proj, RULES, CFG, n_singles=0, n_doubles=0)
    cands = [c for c in build_candidates(proj, st.squad)
             if c.player_id not in {p.player_id for p in st.squad}]  # fmt: skip
    pos = {p.player_id: p.position for p in st.squad}
    singles = sum(_legal(st, cands, [o], [c]) for o in pos for c in cands if c.position == pos[o])
    doubles = 0
    for o1, o2 in itertools.combinations(pos, 2):
        for a in cands:
            for b in cands:
                if a.position != pos[o1] or b.position != pos[o2] or a.player_id == b.player_id:
                    continue
                if pos[o1] == pos[o2] and a.player_id > b.player_id:
                    continue  # the same two players in swapped slots make the same squad
                doubles += _legal(st, cands, [o1, o2], [a, b])
    assert res.singles == singles and res.doubles == doubles > 0
    assert res.screened_in == len(cands) and res.shortlist <= len(cands)
    gains = [r["screen_gain"] for r in res.top_singles]
    assert gains == sorted(gains, reverse=True)


def test_screen_value_is_the_best_xi_and_captain_each_week():
    pos = np.array(["GKP"] * 2 + ["DEF"] * 5 + ["MID"] * 5 + ["FWD"] * 3)
    xp = np.arange(15, dtype=float)[None, :, None] * np.ones((1, 15, 2))
    v = ts._values(xp, pos, np.array([1.0, 0.5]))
    # GK 1; DEF 6,5,4 + MID 11,10 + FWD 14 + best rest of (3,2,9,8,7,13,12) = 13,12,9,8; captain 14
    week = 1 + 6 + 5 + 4 + 11 + 10 + 14 + 13 + 12 + 9 + 8 + 14
    assert v[0] == pytest.approx(week * 1.5)


def test_the_best_moves_are_checked_in_simulated_worlds(world):
    proj, st = world
    res = ts.search(st, proj, RULES, CFG, n_singles=1, n_doubles=1, n_worlds=100)
    assert len(res.checks) == 2
    for c in res.checks:
        assert "error" in c or {"mean", "p10", "p90", "win"} <= set(c["vs_roll"])
    lines = ts.report_lines(res)
    assert lines[0].startswith("transfer search:") and len(lines) >= 3
