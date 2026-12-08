"""FPL gameweek labels on Premier League matches, including rows from a rebuild where only
football-data (dates, no kickoff) and the vaastav archive are available."""

from __future__ import annotations

from datetime import date, datetime

from fpl_agent.db.database import FootballDB
from fpl_agent.db.gameweeks import assign_gameweeks, gameweek_mismatches
from fpl_agent.db.quality import run_checks
from fpl_agent.health import HealthReport
from fpl_agent.pipeline import label_gameweeks

HOME, AWAY, OTHER = 1, 2, 3


def match(db, mid, day, kickoff=None, matchday=None, home=HOME, away=AWAY, season=2025):
    db.con.execute(
        "INSERT INTO matches (match_id, competition_id, season, matchday, kickoff, match_date, "
        "home_team_id, away_team_id, source) VALUES (?, 'ENG1', ?, ?, ?, ?, ?, ?, 'football-data')",
        [mid, season, matchday, kickoff, day, home, away],
    )


def played(db, gw, player, team, kickoff, season=2025):
    db.con.execute(
        "INSERT INTO fpl_points_gw (season, gw, fpl_id, player_id, fixture_id, kickoff) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        [season, gw, player, player, gw * 1000 + player, kickoff],
    )
    db.con.execute(
        "INSERT INTO fpl_players_gw (season, gw, snapshot_at, fpl_id, player_id, team_id) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        [season, gw, kickoff, player, player, team],
    )


def matchday(db, mid):
    return db.con.execute("SELECT matchday, kickoff FROM matches WHERE match_id = ?",
                          [mid]).fetchone()  # fmt: skip


def test_dated_rows_get_fpl_gameweek_and_kickoff_from_the_home_club():
    db = FootballDB()
    ko = datetime(2025, 8, 16, 14, 0)
    match(db, 10, date(2025, 8, 16))
    played(db, 1, 100, HOME, ko)
    played(db, 1, 200, AWAY, ko)
    # a rearranged fixture: FPL played it in GW 30, whatever the league round
    late = datetime(2026, 4, 1, 19, 0)
    match(db, 11, date(2026, 4, 1), home=OTHER)
    played(db, 30, 300, OTHER, late)
    assert assign_gameweeks(db) == 2
    assert matchday(db, 10) == (1, ko)
    assert matchday(db, 11) == (30, late)


def test_ambiguous_or_unknown_dates_stay_empty():
    db = FootballDB()
    match(db, 10, date(2025, 8, 16))
    match(db, 11, date(2025, 8, 23))  # nobody of the home club played that day
    # two FPL kickoffs for the home club on one date: no guess
    played(db, 1, 100, HOME, datetime(2025, 8, 16, 12, 0))
    played(db, 1, 101, HOME, datetime(2025, 8, 16, 17, 0))
    assert assign_gameweeks(db) == 0
    assert matchday(db, 10) == (None, None) and matchday(db, 11) == (None, None)


def test_existing_labels_are_not_changed_but_mismatches_are_reported():
    db = FootballDB()
    ko = datetime(2025, 12, 3, 19, 30)
    match(db, 10, date(2025, 12, 3), kickoff=ko, matchday=14)  # a source's league round
    played(db, 15, 100, HOME, ko)  # FPL's gameweek
    label_gameweeks(db, report := HealthReport())
    assert report.results[0].ok
    assert matchday(db, 10) == (14, ko)
    assert gameweek_mismatches(db) == 1
    warn = [i for i in run_checks(db) if i.check == "gameweek_mismatch"]
    assert warn and warn[0].severity == "warn" and "1 Premier League" in warn[0].detail
