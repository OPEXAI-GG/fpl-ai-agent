"""Exhaustive lineup search: legal XIs, FPL auto-subs and the vice-captain in simulated worlds."""

from __future__ import annotations

import itertools

import numpy as np
import pandas as pd

from fpl_agent.model.project import Projection
from fpl_agent.rules import Rules
from fpl_agent.solver import lineup

RULES = Rules.load(2026)
POS = ["GKP"] * 2 + ["DEF"] * 5 + ["MID"] * 5 + ["FWD"] * 3
IDS = list(range(1, 16))


def proj(points, minutes):
    """One gameweek; `points`/`minutes` are (15, worlds) arrays in IDS order."""
    meta = pd.DataFrame({"player_id": IDS, "position": POS, "team_id": IDS})
    return Projection("t", 2026, [15], meta, np.asarray(points, np.float32)[:, None, :],
                      np.asarray(minutes, np.int16)[:, None, :])  # fmt: skip


def flat(xp, worlds=4, played=None):
    pts = np.tile(np.asarray(xp, float)[:, None], (1, worlds))
    mins = np.full((15, worlds), 90)
    for p, w in (played or {}).items():
        mins[IDS.index(p)] = w
    return pts, mins


def test_every_legal_xi_of_a_full_squad_is_listed():
    xis = lineup.legal_xis(IDS, dict(zip(IDS, POS, strict=True)), RULES)
    assert len(xis) == 550 == len(set(xis))
    for xi in xis:
        pos = [POS[p - 1] for p in xi]
        assert pos.count("GKP") == 1 and 3 <= pos.count("DEF") <= 5 and pos.count("FWD") >= 1
    avoid = lineup.legal_xis(IDS, dict(zip(IDS, POS, strict=True)), RULES, avoid=frozenset({1, 13}))
    assert avoid and not any({1, 13} & set(xi) for xi in avoid)


def test_auto_sub_order_formation_and_goalkeeper():
    # starters 1 (GK), 3,4,5 (DEF), 8,9,10,11 (MID), 13,14,15 (FWD); bench 12 (MID), 6 (DEF), 7, GK 2
    xi = [1, 3, 4, 5, 8, 9, 10, 11, 13, 14, 15]
    pts = np.arange(1, 16, dtype=float)[:, None] * np.ones((15, 3))
    mins = np.full((15, 3), 90)
    mins[IDS.index(3), 0] = (
        0  # world 0: a defender out with only 3 DEF -> the bench DEF (6), not 12
    )
    mins[IDS.index(1), 1] = 0  # world 1: GK out -> bench GK 2
    mins[IDS.index(8), 2] = 0  # world 2: a midfielder out -> first bench player, 12
    p = proj(pts, mins)
    got = lineup.simulated_points(p, IDS, xi, [12, 6, 7, 2], captain=15, vice=14, rules=RULES)
    base = sum(xi) + 15  # captain 15 doubled
    want = np.mean([base - 3 + 6, base - 1 + 2, base - 8 + 12])
    assert got == want


def test_vice_takes_the_armband_only_when_the_captain_does_not_play():
    pts, mins = flat([1] * 15, worlds=2, played={15: [0, 90]})
    pts[IDS.index(14)] = 5.0
    pts[IDS.index(15)] = 9.0
    p = proj(pts, mins)
    xi = [1, 3, 4, 5, 8, 9, 10, 11, 13, 14, 15]
    got = lineup.simulated_points(p, IDS, xi, [12, 6, 7, 2], captain=15, vice=14, rules=RULES)
    # world 0: 15 blanks, bench 12 comes on (1 pt), vice 14 doubled; world 1: 15 doubled
    assert got == np.mean([9 + 1 + 5 + 5, 9 + 5 + 9 + 9 - 1 + 1])


def test_search_finds_the_best_of_every_lineup():
    rng = np.random.default_rng(3)
    pts = rng.gamma(1.5, 2.0, size=(15, 300)).round()
    mins = np.where(rng.random((15, 300)) < 0.8, 90, 0)
    mins[IDS.index(8)] = np.where(rng.random(300) < 0.3, 90, 0)  # a high scorer who rarely plays
    pts[IDS.index(8)] *= 3
    p = proj(pts, mins)
    res = lineup.search(p, IDS, RULES)
    assert res.lineups == 550 * 6 and res.worlds == 300
    mean = pts.mean(axis=1)
    best = -1.0
    for xi in lineup.legal_xis(IDS, dict(zip(IDS, POS, strict=True)), RULES):
        top = sorted(xi, key=lambda q: -mean[q - 1])
        bench_gk = [q for q in (1, 2) if q not in xi]
        out = [q for q in IDS if q not in xi and q not in (1, 2)]
        for order in itertools.permutations(out):
            got = lineup.simulated_points(p, IDS, list(xi), [*order, *bench_gk], top[0], top[1],
                                          RULES)  # fmt: skip
            best = max(best, got)
    assert abs(res.ranked[0]["xp"] - round(best, 2)) < 1e-9
    assert res.vice != res.captain and res.vice in res.xi and res.bench[-1] in (1, 2)
    assert res.xp >= res.ranked[0]["xp"] - 1e-9  # the vice search only adds


def test_vice_search_prefers_the_starter_who_covers():
    pts, mins = flat([2] * 15, worlds=2, played={15: [0, 90]})
    pts[IDS.index(15)] = 10.0
    pts[IDS.index(13)] = 6.0  # best cover
    p = proj(pts, mins)
    xi = [1, 3, 4, 5, 8, 9, 10, 11, 13, 14, 15]
    vice, tried = lineup.best_vice(p, IDS, xi, [12, 6, 7, 2], 15, RULES)
    assert vice == 13 and tried == 10


def test_a_decision_with_the_searched_lineup_is_stored_as_json():
    import json

    from fpl_agent.review import decision_payload
    from fpl_agent.solver.decide import decide
    from tests.test_decide import CFG, projection, state_for

    p, cands = projection(2)
    d = decide(state_for(cands, bank=50), p, RULES, cfg=CFG, use_chips=False)
    ls = d.lineup_search
    assert ls["lineups"] > 0 and ls["xp_after"] >= ls["planner_xp"] - 1e-6
    assert d.captain in d.xi and d.vice in d.xi and len(d.bench) == 4
    json.dumps(decision_payload(d))  # numpy scalars would make the stored decision fail
