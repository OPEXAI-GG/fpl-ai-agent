"""Typed moves ('Konsa > Hill, Palmer > Wirtz') become the squad the planner starts from.

FPL shows this week's transfers only after the deadline; on 30 Nov 2026 a plan was made from the
pre-transfer squad because of that."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from fpl_agent.team.moves import MovesError, moves_observation, parse_moves
from fpl_agent.team.public import PublicView

NOW = datetime(2026, 11, 30, 18, 0, tzinfo=UTC)
TEAMS = [{"id": 1, "short_name": "ARS"}, {"id": 2, "short_name": "BOU"},
         {"id": 3, "short_name": "CHE"}, {"id": 4, "short_name": "LIV"},
         {"id": 5, "short_name": "AVL"}]  # fmt: skip


def el(i, name, pos, team, cost, first="X", second=None):
    return {"id": i, "web_name": name, "element_type": pos, "team": team, "now_cost": cost,
            "first_name": first, "second_name": second or name}  # fmt: skip


BOOT = {
    "teams": TEAMS,
    "elements": [
        el(1, "Konsa", 2, 5, 49, "Ezri", "Konsa Ngoyo"),
        el(2, "Palmer", 3, 3, 97, "Cole"),
        el(3, "Hill", 2, 2, 57, "James"),
        el(4, "Wirtz", 3, 4, 76, "Florian"),
        el(5, "Haaland", 4, 1, 157, "Erling"),
        el(6, "Hill", 3, 1, 50, "Other"),  # a second Hill, a MID
    ],
}


def view(**kw):
    base = dict(entry=1234567, gameweek=13, fetched_at=NOW, deadline_squad=[1, 2, 5],
                deadline_lineup=None, squad=[1, 2, 5], buy={1: 48, 2: 96, 5: 150},
                sell={1: 48, 2: 96, 5: 153}, bank=15, ft_estimate=2)  # fmt: skip
    return PublicView(**{**base, **kw})


def test_parse_accepts_arrows_and_commas():
    assert parse_moves("Konsa > Hill, Palmer -> Wirtz;  Raya → Leno") == [
        ("Konsa", "Hill"), ("Palmer", "Wirtz"), ("Raya", "Leno")]  # fmt: skip
    with pytest.raises(MovesError, match="out > in"):
        parse_moves("Konsa Hill")


def test_moves_replace_players_and_work_out_bank_and_free_transfers():
    # two players are called Hill; only one is a defender who can replace Konsa
    obs = moves_observation(view(), BOOT, parse_moves("Konsa > Hill, Palmer > Wirtz"), NOW, 2026)
    by = {p.element: p for p in obs.players}
    assert set(by) == {3, 4, 5}
    assert by[3].price == 57 and by[4].price == 76 and by[5].price is None  # kept: estimated
    assert obs.bank == 15 + 48 + 96 - 57 - 76  # 2.6m
    assert obs.free_transfers == 0 and obs.transfers_made == 2
    assert obs.kind == "correction" and obs.gameweek == 13 and "estimated" in obs.note


def test_stated_bank_and_free_transfers_win():
    obs = moves_observation(view(), BOOT, [("Konsa", "Hill (BOU)")], NOW, 2026,
                            free_transfers=1, bank=27)  # fmt: skip
    assert (obs.bank, obs.free_transfers) == (27, 1) and "estimated" not in obs.note


@pytest.mark.parametrize(
    "moves, msg",
    [
        ([("Saka", "Hill (BOU)")], "no player called 'Saka' in your squad"),
        ([("Konsa", "Wirtz")], "can only be replaced by a DEF"),
        ([("Konsa", "Haaland")], "already in your squad"),
    ],
)
def test_bad_moves_are_refused_with_a_reason(moves, msg):
    with pytest.raises(MovesError, match=msg):
        moves_observation(view(), BOOT, moves, NOW, 2026)


def test_an_ambiguous_name_asks_for_the_club():
    boot = {**BOOT, "elements": [*BOOT["elements"], el(7, "Hill", 2, 4, 45, "Another")]}
    with pytest.raises(MovesError, match=r"several players.*add the club"):
        moves_observation(view(), boot, [("Konsa", "Hill")], NOW, 2026)


def test_moves_costing_more_than_the_bank_are_refused():
    with pytest.raises(MovesError, match="more than you have"):
        moves_observation(view(bank=0, sell={1: 30, 2: 96, 5: 153}), BOOT,
                          [("Konsa", "Hill (BOU)")], NOW, 2026)  # fmt: skip
