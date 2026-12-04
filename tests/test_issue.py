"""The issue-and-record cycle: observations are stored once per stamp, forecasts are issued only
inside the window (once at the start, once in the final hours), every issued forecast gets a
commitment that a revealed copy verifies against, and an export that lost rows is never marked
safe to publish."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest

from fpl_agent import issue, pit
from fpl_agent.db.database import FootballDB
from tests.web_support import GW, SEASON, make_world

DL = datetime(2026, 12, 6, 11, 0)


def boot(status="a", chance=None, cost=60, gw=15, deadline=DL):
    return {
        "events": [{"id": gw, "deadline_time": deadline.isoformat() + "Z", "finished": False,
                    "is_next": True, "is_current": False}],
        "elements": [
            {"id": 1, "now_cost": cost, "selected_by_percent": "12.5", "status": status,
             "chance_of_playing_next_round": chance, "news": "" if status == "a" else "Knock",
             "news_added": "2026-12-04T10:00:00Z", "transfers_in_event": 100,
             "transfers_out_event": 40, "cost_change_event": 0, "ep_next": "4.5", "form": "5.0"},
            {"id": 2, "now_cost": 45, "selected_by_percent": "0.4", "status": "a",
             "chance_of_playing_next_round": None, "news": "", "news_added": None,
             "transfers_in_event": 0, "transfers_out_event": 0, "cost_change_event": 0,
             "ep_next": "", "form": "0.0"},
        ],
    }  # fmt: skip


def test_observe_is_idempotent_per_stamp_and_keeps_history():
    db = FootballDB()
    at = datetime(2026, 12, 4, 9, 0)
    assert issue.observe(db, boot(), 2026, at) == 2
    assert issue.observe(db, boot(), 2026, at) == 2  # a retried run replaces, never duplicates
    issue.observe(db, boot(status="d", chance=50), 2026, at + timedelta(hours=3))
    obs = issue.observations(db, 2026)
    assert len(obs) == 4 and obs["gw"].eq(15).all()
    p1 = obs[obs["fpl_id"] == 1]
    assert list(p1["status"]) == ["a", "d"] and p1["chance_next"].iloc[-1] == 50
    assert p1["selected_by_percent"].iloc[0] == pytest.approx(12.5)
    assert pd.isna(obs[obs["fpl_id"] == 2]["ep_next"].iloc[0])  # empty string -> missing


def _register(db, gw, at):
    db.upsert("fpl_events", pd.DataFrame([{"season": 2026, "gw": gw, "deadline_time": DL,
                                           "finished": False, "data_checked": False,
                                           "observed_at": at}]))  # fmt: skip
    db.append("projections", pd.DataFrame([{"run_id": f"r{at:%d%H}", "model": "sim-v1",
                                            "created_at": at, "season": 2026, "gw": gw,
                                            "player_id": 1, "xpts": 3.0, "detail": "{}",
                                            "variant": "primary"}]))  # fmt: skip
    pit.register_run(db, f"r{at:%d%H}", 2026, [gw], at, at)


def test_due_opens_once_then_once_more_in_the_final_hours():
    db = FootballDB()
    far = issue.due(db, 2026, 15, DL, DL - timedelta(hours=40))
    assert not far.due and "window opens" in far.reason
    first = issue.due(db, 2026, 15, DL, DL - timedelta(hours=24))
    assert first.due and first.stage == "first"
    _register(db, 15, DL - timedelta(hours=24))
    assert not issue.due(db, 2026, 15, DL, DL - timedelta(hours=20)).due  # already issued
    final = issue.due(db, 2026, 15, DL, DL - timedelta(hours=4))
    assert final.due and final.stage == "final"
    _register(db, 15, DL - timedelta(hours=4))
    assert not issue.due(db, 2026, 15, DL, DL - timedelta(hours=2)).due
    late = issue.due(db, 2026, 15, DL, DL - timedelta(minutes=30))
    assert not late.due and "too late" in late.reason
    assert not issue.due(db, 2026, None, None).due


def test_a_run_from_before_the_window_does_not_count_as_this_weeks_first():
    db = FootballDB()
    _register(db, 15, DL - timedelta(hours=50))  # e.g. a local plan two days early
    assert issue.due(db, 2026, 15, DL, DL - timedelta(hours=20)).stage == "first"


def test_commitment_verifies_and_detects_any_change():
    db = FootballDB()
    _register(db, 15, DL - timedelta(hours=10))
    c = issue.commit(db, "r0601")
    assert c["algo"] == issue.HASH_ALGO and c["eligible"] and c["rows"] == 1
    again = issue.commit(db, "r0601")  # idempotent: same digest, original time kept
    assert again["digest"] == c["digest"] and again["committed_at"] == c["committed_at"]
    shown = issue.reveal(db, "r0601")
    assert issue.verify(shown["rows"], c["digest"])
    shown["rows"][0][3] = 3.0001
    assert not issue.verify(shown["rows"], c["digest"])
    db.con.execute("UPDATE projections SET xpts = 9 WHERE run_id = 'r0601'")
    with pytest.raises(ValueError, match="no longer matches"):
        issue.commit(db, "r0601")
    pub = issue.public_commitment(c)
    assert "rows" in pub and isinstance(pub["deadline"], str) and "xpts" not in json.dumps(pub)


def test_shrunk_tables_blocks_a_broken_export(tmp_path):
    db = FootballDB()
    _register(db, 15, DL - timedelta(hours=10))
    before, after = tmp_path / "before", tmp_path / "after"
    db.export_parquet(before)
    assert issue.shrunk_tables(before, before) == []
    db.con.execute("DELETE FROM projections")
    db.export_parquet(after)
    assert issue.shrunk_tables(before, after) == ["projections: 1 -> 0"]


class FakeFPL:
    def __init__(self, raw):
        self.raw = raw

    def bootstrap_raw(self):
        return self.raw


class DeadFPL:
    def bootstrap_raw(self):
        raise ConnectionError("down")


def test_run_reports_an_unreachable_fpl_without_writing():
    db = FootballDB()
    res = issue.run(db, 2026, fpl=DeadFPL(), update=False)
    assert res.status == "error" and res.observed == 0
    assert issue.observations(db, 2026).empty


def test_run_only_observes_outside_the_window():
    db = FootballDB()
    res = issue.run(db, 2026, fpl=FakeFPL(boot()), now=DL - timedelta(hours=60), update=False)
    assert res.status == "observed" and res.observed == 2 and res.run_id is None
    assert pit.deadline(db, 2026, 15).at == DL  # the deadline is recorded for later scoring


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    path, raw, _ = make_world(tmp_path_factory.mktemp("issue"))
    return path, raw


def test_run_issues_registers_and_commits_on_a_synthetic_world(world, tmp_path):
    path, raw = world
    db = FootballDB(path)
    deadline = pit.utc(raw["events"][GW - 1]["deadline_time"])
    now = deadline - timedelta(hours=20)
    res = issue.run(db, SEASON, fpl=FakeFPL(raw), now=now.replace(tzinfo=UTC), update=False,
                    horizon=2, samples=120)  # fmt: skip
    assert res.status == "issued", res.summary()
    runs = db.query("SELECT run_id, variant, eligible, kind FROM forecast_runs")
    primary = runs[runs["run_id"] == res.run_id].iloc[0]
    assert primary["variant"] == "primary" and primary["eligible"] and primary["kind"] == "live"
    assert (runs["run_id"] == res.issued_run_id).any()
    details = db.query("SELECT detail FROM projections WHERE run_id = ?", [res.issued_run_id])
    assert any("p_start" in json.loads(d) for d in details["detail"])  # minutes are stored
    assert {c["run_id"] for c in res.commitments} == {res.run_id, res.issued_run_id}
    assert any(n.startswith("minutes challenger") for n in res.notes)  # shadow, never blocking
    files = issue.write_commitments(res, tmp_path)
    assert len(files) == 2 and all(f.exists() for f in files)
    again = issue.run(db, SEASON, fpl=FakeFPL(raw), now=(now + timedelta(hours=1)).replace(
        tzinfo=UTC), update=False, horizon=2, samples=120)  # fmt: skip
    assert again.status == "observed" and "already issued" in again.due.reason
    assert "issue: issued" in res.summary() and "commitment GW" in res.summary()
    db.close()


def test_cli_issue_observes_and_writes_workflow_outputs(world, tmp_path, monkeypatch):
    from fpl_agent import cli

    path, raw = world
    out = tmp_path / "gho"
    monkeypatch.setattr("fpl_agent.data.fpl_client.FPLClient", lambda *a, **k: FakeFPL(raw))
    code = cli.main(["issue", "--db", str(path), "--no-update", "--github-output", str(out),
                     "--export", str(tmp_path / "exp")])  # fmt: skip
    assert code == 0
    text = out.read_text()
    assert "status=observed" in text and "issued=false" in text and "publish=true" in text
    assert (Path(tmp_path / "exp") / "fpl_observations.parquet").exists()
