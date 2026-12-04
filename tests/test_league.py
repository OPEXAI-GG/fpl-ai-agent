"""Mini-league mode: rivals' ownership and effective ownership from their public picks, where you
stand against the leader, and readable failures; the website accepts a league as a strategy and
falls back to balanced when the league cannot be read."""

from __future__ import annotations

import pytest

from fpl_agent.data import league
from fpl_agent.web import planning


def standings(rows, name="Office League", per_page=50):
    def page(lid, p):
        chunk = rows[(p - 1) * per_page : p * per_page]
        return {"league": {"id": lid, "name": name},
                "standings": {"results": chunk, "has_next": p * per_page < len(rows)}}  # fmt: skip

    return page


def picks_for(squads):
    def picks(entry, gw):
        if entry not in squads:
            raise ConnectionError("private")
        return {"picks": [{"element": e, "multiplier": m} for e, m in squads[entry]]}

    return picks


def squad(captain, *rest):
    """15 picks: the captain (x2), ten starters, four on the bench (x0)."""
    others = list(rest) + list(range(900, 900 + 14 - len(rest)))
    return [(captain, 2), *[(e, 1) for e in others[:10]], *[(e, 0) for e in others[10:14]]]


ROWS = [
    {"entry": 11, "rank": 1, "total": 700},
    {"entry": 22, "rank": 2, "total": 690},
    {"entry": 33, "rank": 3, "total": 650},
]


def test_rivals_ownership_and_the_gap_to_the_leader():
    squads = {11: squad(5, 6, 7), 22: squad(6, 5, 8)}
    lf = league.league_field(standings(ROWS), picks_for(squads), 99, 13, me=33)
    assert lf.name == "Office League" and lf.size == 3 and lf.rivals == 2
    assert lf.owned[5] == 100.0 and lf.owned[7] == 50.0
    assert lf.eo[5] == pytest.approx((2 + 1) / 2) and lf.eo[6] == pytest.approx((1 + 2) / 2)
    assert lf.me_rank == 3 and lf.me_points == 650 and lf.chase_points == 700
    ch = lf.chase(14)
    assert ch.behind and ch.gap == 50 and ch.weeks_left == 25 and ch.captain_slack > 0
    assert "3 of 3" in ch.note() and "50 points behind" in ch.note()
    assert lf.as_dict()["rivals_read"] == 2


def test_the_leader_chases_second_place_and_plays_safe():
    squads = {22: squad(6), 33: squad(5)}
    lf = league.league_field(standings(ROWS), picks_for(squads), 99, 13, me=11)
    ch = lf.chase(14)
    assert not ch.behind and ch.captain_slack == 0 and "you lead" in ch.note()


def test_unreadable_rivals_are_skipped_and_failures_are_explained():
    lf = league.league_field(standings(ROWS), picks_for({11: squad(5)}), 99, 13, me=33)
    assert lf.rivals == 1  # 22's squad is private
    with pytest.raises(league.LeagueUnavailable, match="not in that league"):
        league.league_field(standings(ROWS), picks_for({}), 99, 13, me=44)
    with pytest.raises(league.LeagueUnavailable, match="no public standings"):
        league.league_field(standings([]), picks_for({}), 99, 13, me=33)
    with pytest.raises(league.LeagueUnavailable, match="None of the rivals"):
        league.league_field(standings(ROWS), picks_for({}), 99, 13, me=33)


def test_a_large_league_reads_only_the_top_rivals():
    rows = [{"entry": 1000 + i, "rank": i + 1, "total": 900 - i} for i in range(120)]
    squads = {r["entry"]: squad(5) for r in rows}
    lf = league.league_field(standings(rows), picks_for(squads), 7, 13, me=999_999,
                             max_rivals=40)  # fmt: skip
    assert lf.rivals == 40 and lf.me_rank is None and lf.chase(14) is None  # you are further down


def test_preferences_need_a_league_before_the_league_strategy_applies():
    assert planning.prefs_of({"strategy": "league"})["strategy"] == "balanced"
    p = planning.prefs_of({"strategy": "league", "league_id": 123})
    assert p == {"strategy": "league", "target_rank": 100_000, "league_id": 123}
    a = planning.plan_key("f", "t", {"strategy": "league", "league_id": 1})
    b = planning.plan_key("f", "t", {"strategy": "league", "league_id": 2})
    c = planning.plan_key("f", "t", {"strategy": "balanced", "league_id": 2})
    assert a != b and c == planning.plan_key("f", "t", {"strategy": "balanced"})
    assert "league" in planning.STRATEGIES


class _Fetched:
    def __init__(self, body):
        self.body = body


class _Gateway:
    def __init__(self, rows, squads):
        self.rows, self.squads = rows, squads

    def league_page(self, lid, page):
        if self.rows is None:
            raise ConnectionError("down")
        return _Fetched(standings(self.rows)(lid, page))

    def picks(self, entry, gw, final=False):
        return _Fetched(picks_for(self.squads)(entry, gw))


def _shared():
    from types import SimpleNamespace

    import pandas as pd

    pool = pd.DataFrame({"fpl_id": [5, 6, 7], "player_id": [105, 106, 107]})
    return SimpleNamespace(pool=pool, eo={105: 0.9}, ownership={105: 50.0})


def test_strategy_inputs_use_the_league_and_fall_back_when_it_cannot_be_read():
    prefs = {"strategy": "league", "league_id": 99}
    gw = _Gateway(ROWS, {11: squad(5, 6), 22: squad(6, 7)})
    own, eo, cfg, chase, notes = planning.strategy_inputs(_shared(), 14, prefs, gw, {}, 33)
    assert own == {105: 50.0, 106: 100.0, 107: 50.0} and eo[106] == pytest.approx(1.5)
    assert cfg.risk_lambda > 0 and chase.behind and "Office League" in notes[0]
    down = planning.strategy_inputs(_shared(), 14, prefs, _Gateway(None, {}), {}, 33)
    assert down[1] == {105: 0.9} and "planned as balanced" in down[4][0]
