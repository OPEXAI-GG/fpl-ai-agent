"""FPL's own per-match data as the detailed source when FotMob and Understat have nothing.

FotMob answers 401 to its API since November 2026 and Understat shows a maintenance page, so the
newest Premier League matches would otherwise reach the player-rate and team-strength models with
no xG and no defensive counts at all. A tiny hand-built database checks the mapping."""

from __future__ import annotations

import json
from datetime import date, datetime

import numpy as np
import pandas as pd
import pytest

from fpl_agent.db.database import FootballDB
from fpl_agent.model import features, players, strength

HOME, AWAY, OTHER = 1, 2, 3


def _stats(xg, xa, cbi, tackles, rec, goals=0):
    return json.dumps({
        "minutes": 90, "expected_goals": f"{xg:.2f}", "expected_assists": f"{xa:.2f}",
        "clearances_blocks_interceptions": cbi, "tackles": tackles, "recoveries": rec,
        "goals_scored": goals, "assists": 0, "yellow_cards": 0, "red_cards": 0,
    })  # fmt: skip


@pytest.fixture()
def db(tmp_path):
    db = FootballDB(tmp_path / "t.duckdb")
    db.upsert("competitions", pd.DataFrame([{"competition_id": "ENG1", "name": "PL", "tier": 1}]))
    db.upsert("matches", pd.DataFrame([
        # 10: covered by FotMob; 11: only FPL has detail; 12: last season, same FPL fixture id 11
        {"match_id": 10, "competition_id": "ENG1", "season": 2026, "match_date": date(2026, 10, 4),
         "home_team_id": HOME, "away_team_id": AWAY, "home_goals": 1, "away_goals": 0,
         "finished": True},
        {"match_id": 11, "competition_id": "ENG1", "season": 2026, "match_date": date(2026, 11, 8),
         "home_team_id": AWAY, "away_team_id": HOME, "home_goals": 2, "away_goals": 2,
         "finished": True},
        {"match_id": 12, "competition_id": "ENG1", "season": 2025, "match_date": date(2025, 11, 8),
         "home_team_id": OTHER, "away_team_id": HOME, "home_goals": 0, "away_goals": 0,
         "finished": True},
    ]))  # fmt: skip
    # FPL fixture ids restart every season; the stored map holds this season's
    db.upsert("match_ids", pd.DataFrame([
        {"source": "fpl", "source_id": "10", "match_id": 10},
        {"source": "fpl", "source_id": "11", "match_id": 11},
    ]))  # fmt: skip
    snap = datetime(2026, 10, 1)
    db.upsert("fpl_players_gw", pd.DataFrame([
        {"season": 2026, "gw": 6, "snapshot_at": snap, "fpl_id": 100, "player_id": 100,
         "team_id": HOME, "position": "DEF"},
        {"season": 2026, "gw": 6, "snapshot_at": snap, "fpl_id": 200, "player_id": 200,
         "team_id": AWAY, "position": "FWD"},
        {"season": 2026, "gw": 6, "snapshot_at": snap, "fpl_id": 300, "player_id": 300,
         "team_id": OTHER, "position": "MID"},  # joins HOME before GW10
        {"season": 2026, "gw": 10, "snapshot_at": datetime(2026, 11, 3), "fpl_id": 300,
         "player_id": 300, "team_id": HOME, "position": "MID"},
        {"season": 2025, "gw": 11, "snapshot_at": datetime(2025, 11, 3), "fpl_id": 100,
         "player_id": 100, "team_id": HOME, "position": "DEF"},
    ]))  # fmt: skip
    pts = []
    for season, gw, fixture, pid, st in [
        (2026, 6, 10, 100, _stats(0.10, 0.00, 6, 2, 4)),
        (2026, 6, 10, 200, _stats(0.80, 0.10, 0, 1, 3)),
        (2026, 10, 11, 100, _stats(0.05, 0.20, 8, 3, 5)),
        (2026, 10, 11, 200, _stats(1.30, 0.00, 1, 0, 2, goals=2)),
        (2026, 10, 11, 300, _stats(0.40, 0.30, 1, 2, 6)),
        (2025, 11, 11, 100, _stats(0.90, 0.90, 9, 9, 9)),  # last season: must not map to 11
    ]:
        pts.append({"season": season, "gw": gw, "fpl_id": pid, "player_id": pid,
                    "fixture_id": fixture, "minutes": 90, "total_points": 2, "stats": st})  # fmt: skip
    db.upsert("fpl_points_gw", pd.DataFrame(pts))
    # FotMob has match 10 only, with team xG and xG for the players who had any
    db.upsert("appearances", pd.DataFrame([
        {"match_id": 10, "player_id": 100, "team_id": HOME, "source": "fotmob", "minutes": 90,
         "position": "DEF"},
        {"match_id": 10, "player_id": 200, "team_id": AWAY, "source": "fotmob", "minutes": 90,
         "position": "FWD"},
    ]))  # fmt: skip
    db.upsert("team_match", pd.DataFrame([
        {"match_id": 10, "team_id": HOME, "source": "fotmob", "is_home": True, "xg_for": 1.1},
        {"match_id": 10, "team_id": AWAY, "source": "fotmob", "is_home": False, "xg_for": 0.9},
    ]))  # fmt: skip
    db.upsert("player_match_stats", pd.DataFrame([
        {"match_id": 10, "player_id": 200, "source": "fotmob", "stat": "xG", "value": 0.85},
        {"match_id": 10, "player_id": 100, "source": "fotmob", "stat": "cbit", "value": 8.0},
    ]))  # fmt: skip
    yield db
    db.close()


def test_fpl_match_frame_maps_clubs_counts_and_team_xg(db):
    fpl = features.fpl_match_frame(db).set_index(["match_id", "player_id"])
    assert set(fpl.index) == {(10, 100), (10, 200), (11, 100), (11, 200), (11, 300)}
    r = fpl.loc[(11, 100)]
    assert (r.team_id, r.position, r.comp, r.season) == (HOME, "DEF", "ENG1", 2026)
    assert r.cbit == 11 and r.cbirt == 16  # CBI + tackles; + recoveries
    assert fpl.loc[(11, 300)].team_id == HOME  # the club nearest that gameweek, after his move
    assert r.team_xg == pytest.approx(0.05 + 0.40)  # HOME's players in match 11
    assert fpl.loc[(11, 200)].team_xg == pytest.approx(1.30)


def test_detail_frame_takes_each_match_from_one_source(db):
    d = features.detail_frame(db)
    m10 = d[d.match_id == 10].set_index("player_id")
    assert m10.loc[200, "xg"] == pytest.approx(0.85)  # FotMob's value, not FPL's 0.80
    assert np.isnan(m10.loc[100, "xg"])  # FotMob lists no xG for him: kept as FotMob has it
    assert len(d[d.match_id == 11]) == 3  # FPL fills the match FotMob does not have
    assert not d.duplicated(["match_id", "player_id"]).any()


def test_team_strength_uses_fpl_xg_only_where_no_source_has_any(db):
    m = strength.load_matches(db).set_index("match_date")
    assert m.loc[date(2026, 10, 4), "hxg"] == pytest.approx(1.1)  # FotMob kept
    assert m.loc[date(2026, 11, 8), "hxg"] == pytest.approx(1.30)  # AWAY at home, from FPL
    assert m.loc[date(2026, 11, 8), "axg"] == pytest.approx(0.45)
    assert np.isnan(m.loc[date(2025, 11, 8), "hxg"])  # no detail anywhere: goals only


def test_a_player_without_xg_in_a_match_that_has_xg_still_adds_exposure(db):
    """FotMob records xG only for players who had some. Leaving those matches out of a player's
    exposure inflated the attacking share of everyone who rarely shoots."""
    pm = features.detail_frame(db)
    frame = features.player_gw_frame(db)
    rates = players.fit_player_rates(pm, frame, {100: "DEF", 200: "FWD", 300: "MID"}, 2026)
    rates = rates.set_index("player_id")
    with_zero = pm.copy()
    with_zero.loc[(with_zero.match_id == 10) & (with_zero.player_id == 100), "xg"] = 0.0
    same = players.fit_player_rates(
        with_zero, frame, {100: "DEF", 200: "FWD", 300: "MID"}, 2026
    ).set_index("player_id")
    assert rates.loc[100, "xg_share"] == pytest.approx(same.loc[100, "xg_share"])
