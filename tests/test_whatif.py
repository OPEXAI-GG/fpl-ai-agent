""" "Check my move": the named moves are made exactly, scored in the same worlds as rolling and the
plan, and bad input is refused with a message a manager can act on."""

import pytest

from fpl_agent.solver import whatif
from fpl_agent.solver.planner import solve_plan
from tests.test_decide import CFG, RULES, projection, state_for


@pytest.fixture(scope="module")
def world():
    proj, cands = projection(3)
    st = state_for(cands, bank=50, ft=1)
    return proj, cands, st


def _swap(proj, st, rank=0, out_at=5, spend=None):
    """A legal same-position swap: a squad player out, the best non-squad player of his position
    in (or the `rank`-th best)."""
    owned = {p.player_id for p in st.squad}
    clubs: dict[int, int] = {}
    for p in st.squad:
        clubs[p.team_id] = clubs.get(p.team_id, 0) + 1
    mean = dict(zip(proj.meta["player_id"], proj.mean().sum(axis=1), strict=True))
    out = st.squad[out_at]
    pool = [int(r.player_id) for r in proj.meta.itertuples()
            if r.position == out.position and int(r.player_id) not in owned
            and int(r.price) <= out.sell_price + (st.bank if spend is None else spend)
            and (clubs.get(int(r.team_id), 0) < 3 or int(r.team_id) == out.team_id)]  # fmt: skip
    pool.sort(key=lambda p: -mean[p])
    return out.player_id, pool[rank]


def test_the_named_move_is_made_and_compared_in_the_same_worlds(world):
    proj, _, st = world
    o, i = _swap(proj, st)
    c = whatif.check_moves(st, proj, RULES, [(o, i)], cfg=CFG, n_worlds=80)
    assert c.moves == [(o, i)] and c.hits == 0 and c.worlds == 80
    assert -50 < c.vs_roll.mean < 50 and c.vs_roll.p10 <= c.vs_roll.mean <= c.vs_roll.p90
    assert 0.0 <= c.vs_plan.win <= 1.0
    d = c.as_dict()
    assert d["verdict"] and "Against rolling" in d["verdict"]
    assert set(d) >= {"vs_roll", "vs_plan", "plan_moves", "horizon_points", "this_week_xp"}


def test_checking_the_plans_own_move_matches_the_plan(world):
    proj, _, st = world
    base = whatif.base_input(st, proj, set())
    best = solve_plan(base, CFG)
    pairs = list(zip(best.first.transfers_out, best.first.transfers_in, strict=False))
    if not pairs:
        pytest.skip("the plan rolls in this world")
    c = whatif.check_moves(st, proj, RULES, pairs, cfg=CFG, n_worlds=60)
    assert abs(c.vs_plan.mean) < 1e-9 and c.plan_moves == pairs


def test_two_moves_with_one_free_transfer_cost_a_hit(world):
    proj, _, st = world
    o1, i1 = _swap(proj, st, 0, spend=0)
    fwd = next(k for k, p in enumerate(st.squad) if p.position == "FWD")
    club = dict(zip(proj.meta["player_id"].astype(int), proj.meta["team_id"].astype(int),
                    strict=True))  # fmt: skip
    o2, i2 = next(sw for r in range(10) if club[(sw := _swap(proj, st, r, fwd, spend=0))[1]]
                  != club[i1])  # fmt: skip
    c = whatif.check_moves(st, proj, RULES, [(o1, i1), (o2, i2)], cfg=CFG, n_worlds=40)
    assert c.hits == 1 and any("hit" in n for n in c.notes)
    assert "4-point hit" in whatif.verdict(c)


def test_bad_moves_are_refused_with_a_reason(world):
    proj, _, st = world
    names = {p.player_id: f"P{p.player_id}" for p in st.squad}
    o, i = _swap(proj, st)
    gk = next(p.player_id for p in st.squad if p.position == "GKP")
    cases = [
        ([], "at least one move"),
        ([(i, o)], "not in your squad"),
        ([(o, st.squad[6].player_id)], "already in your squad"),
        ([(gk, i)], "can only be replaced"),
        ([(o, i), (o, i)], "only once"),
        ([(o, 10**9)], "no forecast"),
        ([(o, i)] * 6, "At most"),
    ]
    for moves, msg in cases:
        with pytest.raises(whatif.MoveError, match=msg):
            whatif.check_moves(st, proj, RULES, moves, cfg=CFG, n_worlds=10, names=names)


def test_a_move_that_breaks_the_budget_is_refused(world):
    proj, cands, _ = world
    poor = state_for(cands, bank=0, ft=1)
    owned = {p.player_id for p in poor.squad}
    out = min(poor.squad, key=lambda p: p.sell_price)
    price = dict(zip(proj.meta["player_id"].astype(int), proj.meta["price"].astype(int),
                     strict=True))  # fmt: skip
    dear = max((int(r.player_id) for r in proj.meta.itertuples()
                if r.position == out.position and int(r.player_id) not in owned),
               key=lambda p: price[p])  # fmt: skip
    if price[dear] <= out.sell_price:
        pytest.skip("no dearer player in this world")
    with pytest.raises(whatif.MoveError, match="do not fit"):
        whatif.check_moves(poor, proj, RULES, [(out.player_id, dear)], cfg=CFG, n_worlds=10)
