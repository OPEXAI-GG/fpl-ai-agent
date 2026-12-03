"""Squad alerts come only from changes FPL published since the look-back start, ranked by what the
player does in the squad; the source view tells a stale critical source from a stale optional one."""

from __future__ import annotations

import json
from datetime import datetime, timedelta

import pandas as pd

from fpl_agent import alerts, issue, sources
from fpl_agent.db.database import FootballDB
from tests.test_issue import boot

T0 = datetime(2026, 12, 4, 9, 0)


def _two(db, **after):
    issue.observe(db, boot(), 2026, T0)
    issue.observe(db, boot(**after), 2026, T0 + timedelta(hours=3))


def test_a_flag_on_the_captain_is_high_and_says_what_to_do():
    db = FootballDB()
    _two(db, status="d", chance=25)
    found = alerts.changes(db, 2026, T0 + timedelta(minutes=1), T0 + timedelta(hours=4))
    assert len(found) == 1 and found[0].worse
    a = alerts.for_squad(found, xi=[1, 2], bench=[], captain=1, vice=2)
    assert a[0].severity == "high" and a[0].role == "captain"
    assert "25% to play" in a[0].what and "Knock" in a[0].what and "vice" in a[0].what
    bench = alerts.for_squad(found, xi=[2], bench=[1], captain=2, vice=None)
    assert bench[0].severity == "low"
    assert alerts.for_squad(found, xi=[2], bench=[], captain=2, vice=None) == []  # not yours


def test_no_change_no_alert_and_one_observation_is_not_enough():
    db = FootballDB()
    issue.observe(db, boot(), 2026, T0)
    assert alerts.changes(db, 2026, T0 - timedelta(hours=1), T0 + timedelta(hours=1)) == []
    issue.observe(db, boot(), 2026, T0 + timedelta(hours=3))
    assert alerts.changes(db, 2026, T0, T0 + timedelta(hours=4)) == []


def test_price_moves_matter_for_planned_moves_only():
    db = FootballDB()
    _two(db, cost=61)
    found = alerts.changes(db, 2026, T0, T0 + timedelta(hours=4))
    assert alerts.for_squad(found, xi=[1], bench=[], captain=None, vice=None) == []
    buy = alerts.for_squad(found, xi=[], bench=[], captain=None, vice=None, buying=[1])
    assert buy[0].role == "planned signing" and "+0.1m" in buy[0].what
    db2 = FootballDB()
    _two(db2, cost=59)
    sale = alerts.for_squad(alerts.changes(db2, 2026, T0, T0 + timedelta(hours=4)), xi=[],
                            bench=[], captain=None, vice=None, selling=[1])  # fmt: skip
    assert sale[0].role == "planned sale" and "-0.1m" in sale[0].what


def test_recovery_is_reported_as_good_news():
    db = FootballDB()
    issue.observe(db, boot(status="d", chance=25), 2026, T0)
    issue.observe(db, boot(), 2026, T0 + timedelta(hours=3))
    a = alerts.for_squad(alerts.changes(db, 2026, T0, T0 + timedelta(hours=4)), xi=[1],
                         bench=[], captain=None, vice=None)  # fmt: skip
    assert a[0].severity == "low" and "back to 100%" in a[0].what


def test_for_entry_reads_the_owners_stored_plan_and_formats():
    db = FootballDB()
    _two(db, status="i", chance=0)
    db.append("fpl_players_gw", pd.DataFrame([{"season": 2026, "gw": 15, "snapshot_at": T0,
                                               "fpl_id": f, "player_id": 100 + f}
                                              for f in (1, 2)]))  # fmt: skip
    db.append("players", pd.DataFrame([{"player_id": 101, "name": "Alpha"},
                                       {"player_id": 102, "name": "Beta"}]))  # fmt: skip
    db.append("decisions", pd.DataFrame([{"season": 2026, "gw": 15, "created_at": T0,
                                          "mode": "dry", "payload": json.dumps({
                                              "xi": [101, 102], "bench": [], "captain": 101,
                                              "vice": 102, "transfers_in": [],
                                              "transfers_out": []})}]))  # fmt: skip
    found = alerts.for_entry(db, 2026, 999, hours=6, now=T0 + timedelta(hours=4))
    assert [a.role for a in found] == ["captain"]
    text = alerts.format_alerts(found, alerts.names(db, 2026))
    assert "Alpha (captain)" in text and "injured" in text
    assert "No squad alerts" in alerts.format_alerts([])


def test_source_health_flags_stale_critical_sources():
    db = FootballDB()
    now = datetime(2026, 12, 4, 12, 0)
    db.append("ingest_log", pd.DataFrame([
        {"source": "fpl", "run_at": now - timedelta(hours=2), "table_name": "x", "rows": 5,
         "note": ""},
        {"source": "fotmob", "run_at": now - timedelta(days=30), "table_name": "x", "rows": 5,
         "note": ""},
        {"source": "understat", "run_at": now - timedelta(hours=1), "table_name": "x", "rows": 0,
         "note": "empty runs do not count"},
    ]))  # fmt: skip
    rows = {r["source"]: r for r in sources.health(db, now)}
    assert rows["fpl"]["state"] == "fresh" and rows["fpl"]["critical"]
    assert rows["fotmob"]["state"] == "stale" and not rows["fotmob"]["critical"]
    assert rows["understat"]["state"] == "never"
    text = sources.format_health(list(rows.values()))
    assert "critical sources fresh" in text
    stale = sources.health(db, now + timedelta(days=3))
    assert "CRITICAL SOURCE NOT FRESH: fpl" in sources.format_health(stale)


def test_cli_alerts_and_sources(tmp_path, monkeypatch, capsys):
    from fpl_agent import cli

    path = tmp_path / "db.duckdb"
    db = FootballDB(path)
    _two(db, status="d", chance=50)
    db.close()
    monkeypatch.setattr(alerts, "_public_squad", lambda e: {"xi": [1], "bench": [],
                                                            "captain": 1, "vice": None})  # fmt: skip
    monkeypatch.setattr(alerts, "datetime", type("D", (), {"now": staticmethod(
        lambda tz=None: T0 + timedelta(hours=4))}))  # fmt: skip
    assert cli.main(["alerts", "--db", str(path), "--entry", "5", "--hours", "6"]) == 0
    assert "captain" in capsys.readouterr().out
    assert cli.main(["sources", "--db", str(path), "--json"]) == 0  # observing logs fpl rows
    assert '"source": "fpl"' in capsys.readouterr().out
