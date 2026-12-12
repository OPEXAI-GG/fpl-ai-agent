"""football-docs as a second, independent witness of the FPL API's shape.

Our contracts and parsers are already tested against our own recorded responses. These tests check
them against football-docs' dated field observations (third_party/football-docs, MIT), so a field
we rely on that FPL no longer returns, or returns with another type, fails here even when our own
recordings are older. Every field read below is one that code in src/ reads."""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
from pathlib import Path

import httpx
import pytest

from fpl_agent import contracts
from fpl_agent.data import football_docs as fd
from fpl_agent.data.schemas import Bootstrap, Fixture
from fpl_agent.issue import OBS_FIELDS
from fpl_agent.model.features import STAT_FIELDS

OBS = fd.load_observations()


# ---- the pinned copy -------------------------------------------------------------------------
def test_pinned_copy_has_provenance_and_licence():
    prov = fd.provenance()
    assert re.fullmatch(r"[0-9a-f]{40}", prov["commit"])
    assert prov["license"] == "MIT"
    assert "MIT License" in (fd.REFERENCE_DIR / "LICENSE").read_text(encoding="utf-8")
    assert {"bootstrap-static", "fixtures", "event-12-live", "entry-history"} <= OBS.keys()


def test_an_altered_copy_is_refused(tmp_path):
    ref = tmp_path / "football-docs"
    shutil.copytree(fd.REFERENCE_DIR, ref)
    path = ref / fd.OBSERVATIONS
    path.write_bytes(path.read_bytes().replace(b'"number"', b'"string"', 1))
    with pytest.raises(fd.FootballDocsError, match="SHA-256"):
        fd.load_observations(ref)


@pytest.mark.parametrize(
    "bad",
    [None, [], {}, {"provider": "opta"}, {"provider": "fantasy-premier-league"},
     {"provider": "fantasy-premier-league", "observations": [{"name": "x"}]}],
)  # fmt: skip
def test_wrong_formats_are_refused(bad):
    with pytest.raises(fd.FootballDocsError):
        fd.parse_observations(bad)


def test_field_diff_reports_added_removed_and_retyped():
    old = {"a": {"fields": {"x": ["number"], "y": ["string"]}}, "gone": {"fields": {"z": ["null"]}}}
    new = {"a": {"fields": {"x": ["null", "number"], "w": ["boolean"]}}}
    assert fd.field_diff(old, new) == {
        "a": {"added": ["w"], "removed": ["y"], "retyped": ["x"]},
        "gone": {"added": [], "removed": ["z"], "retyped": []},
    }
    assert fd.field_diff(OBS, OBS) == {}


# ---- payloads built only from what football-docs observed -------------------------------------
PLACEHOLDER = {"number": 1, "string": "2026-12-05T11:00:00Z", "boolean": False, "null": None}


def skeleton(obs: dict, prefer_null: bool = False):
    """A minimal response with every observed field and nothing else. Arrays get one element;
    leaves get a value of an observed type (null first when prefer_null and null was seen)."""
    tree: dict = {}
    for path in obs["fields"]:
        node = tree
        for tok in re.findall(r"\[\]|[^.\[\]]+", path):
            node = node.setdefault(tok, {})
    types = fd.fields(obs)
    types[""] = {obs["top_level_type"]}

    def build(node: dict, path: str):
        if "[]" in node:
            return [build(node["[]"], path + "[]")]
        if node:
            return {k: build(v, f"{path}.{k}" if path else k) for k, v in node.items()}
        seen = types.get(path, {"null"})
        order = ["null", "number", "string", "boolean"] if prefer_null else [
            "number", "string", "boolean", "null"]  # fmt: skip
        if "array" in seen and not ({"null"} & seen and prefer_null):
            return []
        if "object" in seen and not ({"null"} & seen and prefer_null):
            return {}
        return next(PLACEHOLDER[t] for t in order if t in seen)

    return build(tree, "")


@pytest.mark.parametrize("prefer_null", [False, True])
def test_contracts_accept_the_observed_shape(prefer_null):
    boot = skeleton(OBS["bootstrap-static"], prefer_null)
    assert contracts.fpl_bootstrap(boot) == []
    assert contracts.fpl_fixtures(skeleton(OBS["fixtures"], prefer_null)) == []
    assert contracts.fpl_live(skeleton(OBS["event-12-live"], prefer_null)) == []


@pytest.mark.parametrize("prefer_null", [False, True])
def test_typed_schemas_accept_the_observed_shape(prefer_null):
    """Pydantic checks names and types: a field FPL sends as null, or as a string where we expect a
    number, fails validation here."""
    Bootstrap.model_validate(skeleton(OBS["bootstrap-static"], prefer_null))
    for fx in skeleton(OBS["fixtures"], prefer_null):
        Fixture.model_validate(fx)


# ---- fields read directly from raw responses ----------------------------------------------------
LIVE_STATS = {v for v in STAT_FIELDS.values() if v != "xP"} | {  # xP comes from vaastav, not FPL
    "minutes", "total_points", "bps", "bonus",  # db/ingest_fpl.ingest_live
    "clearances_blocks_interceptions", "tackles", "recoveries",  # model/features.fpl_match_frame
}  # fmt: skip

READS = {
    "bootstrap-static": (
        [f"elements[].{f}" for f in OBS_FIELDS.values()]  # issue.observe
        + ["elements[].first_name", "elements[].second_name",  # db/ingest_fpl
           "elements[].cost_change_start",  # data/entry.squad_from_entry (purchase price)
           "teams[].name", "events[].deadline_time"]
    ),
    "fixtures": ["[].team_h_score", "[].team_a_score", "[].team_h_difficulty", "[].event"],
    "event-12-live": [f"elements[].stats.{s}" for s in sorted(LIVE_STATS)]
    + ["elements[].explain[].fixture", "elements[].explain[].stats[].points"],
    "entry-history": ["chips[].name", "chips[].event", "current[].event",
                      "current[].event_transfers"],  # data/entry
    "entry-transfers": ["[].time", "[].event", "[].element_in", "[].element_in_cost"],
    "entry-picks-12": ["picks[].element", "entry_history.bank", "entry_history.value"],
    "league-classic-page-1": ["league.name", "standings.has_next", "standings.results[].entry",
                              "standings.results[].rank", "standings.results[].rank_sort",
                              "standings.results[].total"],  # data/league
}  # fmt: skip


@pytest.mark.parametrize("endpoint", READS)
def test_every_field_we_read_was_observed(endpoint):
    seen = fd.fields(OBS[endpoint])
    assert [p for p in READS[endpoint] if p not in seen] == []


def test_our_recorded_bootstrap_has_no_field_football_docs_lacks():
    """Our test fixture should not depend on fields FPL has since dropped."""
    recorded = json.loads(
        (Path(__file__).parent / "fixtures" / "bootstrap-static.json").read_text()
    )
    seen = fd.fields(OBS["bootstrap-static"])
    for key in ("elements", "teams", "events"):
        missing = [f for f in recorded[key][0] if f"{key}[].{f}" not in seen]
        assert missing == [], key


# ---- the update script ------------------------------------------------------------------------
def _script():
    path = Path(__file__).parent.parent / "scripts" / "update_football_docs.py"
    spec = importlib.util.spec_from_file_location("update_football_docs", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_update_script_shows_the_diff_then_writes_a_verified_copy(tmp_path, monkeypatch, capsys):
    mod = _script()
    ref = tmp_path / "football-docs"
    shutil.copytree(fd.REFERENCE_DIR, ref)
    raw = json.loads((ref / fd.OBSERVATIONS).read_text(encoding="utf-8"))
    raw["observations"][0]["fields"]["elements[].new_field"] = ["number"]
    body = json.dumps(raw).encode()
    urls = []

    def fake_get(url, **_):
        urls.append(url)
        return httpx.Response(200, content=body, request=httpx.Request("GET", url))

    monkeypatch.setattr(mod, "REFERENCE_DIR", ref)
    monkeypatch.setattr(mod.httpx, "get", fake_get)
    sha = "a" * 40

    assert mod.main([sha]) == 0
    assert "elements[].new_field" in capsys.readouterr().out
    assert (
        fd.sha256(ref / fd.OBSERVATIONS) == fd.provenance(ref)["files"][fd.OBSERVATIONS]["sha256"]
    )

    assert mod.main([sha, "--write"]) == 0
    assert urls[0].endswith(f"/{sha}/data/fpl-observations.json")
    assert fd.provenance(ref)["commit"] == sha
    assert "elements[].new_field" in fd.fields(fd.load_observations(ref)["bootstrap-static"])


def test_update_script_requires_a_full_commit_sha():
    with pytest.raises(SystemExit):
        _script().main(["main"])


# ---- live responses against the reference (the data update's shape check) ---------------------
def test_payload_fields_use_football_docs_notation():
    got = fd.payload_fields({"elements": [{"id": 1, "news": None, "ok": True}], "n": 2.5})
    assert got == {
        "elements": {"array"}, "elements[]": {"object"}, "elements[].id": {"number"},
        "elements[].news": {"null"}, "elements[].ok": {"boolean"}, "n": {"number"},
    }  # fmt: skip
    assert fd.payload_fields([{"a": [1]}])["[].a[]"] == {"number"}


def test_live_drift_is_empty_for_a_response_built_from_the_observation():
    for name in ("bootstrap-static", "fixtures", "event-12-live"):
        assert fd.live_drift(OBS[name], skeleton(OBS[name])) == {
            "added": [], "removed": [], "retyped": []}  # fmt: skip


def test_live_drift_names_removed_retyped_and_added_fields():
    obs = {"fields": {"elements": ["array"], "elements[]": ["object"],
                      "elements[].id": ["number"], "elements[].cost": ["number"],
                      "elements[].news": ["string", "null"], "events": ["array"],
                      "events[]": ["object"], "events[].id": ["number"]}}  # fmt: skip
    live = {"elements": [{"id": "7", "news": None, "extra": 1}], "events": []}
    assert fd.live_drift(obs, live) == {
        "added": ["elements[].extra"],
        "removed": ["elements[].cost"],  # events[].id is not missing: the array was empty
        "retyped": ["elements[].id"],
    }


def test_shape_check_notes_drift_without_failing_the_update():
    from fpl_agent.health import HealthReport
    from fpl_agent.pipeline import shape_check

    report = HealthReport()
    shape_check(report, "fixtures", skeleton(OBS["fixtures"]))
    broken = skeleton(OBS["fixtures"])
    del broken[0]["kickoff_time"]
    shape_check(report, "fixtures", broken)
    same, drifted = report.results
    assert same.ok and same.error is None and same.rows == len(OBS["fixtures"]["fields"])
    assert drifted.ok and not report.failed  # recorded, not alerted: the contracts are the gate
    assert (
        drifted.error.startswith("note: removed since 2026-") and "[].kickoff_time" in drifted.error
    )


def test_shape_check_of_a_damaged_copy_is_a_failed_optional_step(monkeypatch):
    from fpl_agent.health import HealthReport
    from fpl_agent.pipeline import shape_check

    def broken(*_a, **_k):
        raise fd.FootballDocsError("does not match the SHA-256")

    monkeypatch.setattr(fd, "load_observations", broken)
    report = HealthReport()
    shape_check(report, "fixtures", [])
    (r,) = report.results
    assert not r.ok and not r.critical and "SHA-256" in r.error
