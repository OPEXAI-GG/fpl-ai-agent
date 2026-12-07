"""Independent reference for the FPL API's response shape, from football-docs.

football-docs (https://github.com/withqwerty/football-docs, MIT) publishes dated observations of
which fields each public FPL endpoint returns and their JSON types. A pinned copy lives in
`third_party/football-docs/`, checked against the SHA-256 in its PROVENANCE.json. The tests use it
as a second source, next to our own recorded responses, for the fields our code relies on; the
update script uses `field_diff` to show what changed upstream before a new copy is accepted.

This is reference data about the API, not football data: nothing here enters the database.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

REFERENCE_DIR = Path(__file__).resolve().parents[3] / "third_party" / "football-docs"
OBSERVATIONS = "fpl-observations.json"


class FootballDocsError(RuntimeError):
    """The pinned reference is missing, altered, or not in the expected format."""


def provenance(ref_dir: Path = REFERENCE_DIR) -> dict[str, Any]:
    return json.loads((ref_dir / "PROVENANCE.json").read_text(encoding="utf-8"))


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_observations(ref_dir: Path = REFERENCE_DIR) -> dict[str, dict[str, Any]]:
    """Observations keyed by name (e.g. 'bootstrap-static'), after the integrity check."""
    path = ref_dir / OBSERVATIONS
    expected = provenance(ref_dir)["files"][OBSERVATIONS]["sha256"]
    if sha256(path) != expected:
        raise FootballDocsError(f"{path} does not match the SHA-256 in PROVENANCE.json")
    raw = json.loads(path.read_text(encoding="utf-8"))
    return parse_observations(raw)


def parse_observations(raw: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(raw, dict) or raw.get("provider") != "fantasy-premier-league":
        raise FootballDocsError("not a football-docs FPL observation file")
    out: dict[str, dict[str, Any]] = {}
    for obs in raw.get("observations") or []:
        if not isinstance(obs, dict) or not isinstance(obs.get("fields"), dict):
            raise FootballDocsError(f"observation without fields: {obs!r:.80}")
        out[obs["name"]] = obs
    if not out:
        raise FootballDocsError("no observations")
    return out


def fields(obs: dict[str, Any]) -> dict[str, set[str]]:
    """Field path ('elements[].now_cost') -> observed JSON types ('number', 'null', ...)."""
    return {path: set(types) for path, types in obs["fields"].items()}


def field_diff(
    old: dict[str, dict[str, Any]], new: dict[str, dict[str, Any]]
) -> dict[str, dict[str, list[str]]]:
    """Per endpoint: field paths added and removed, and paths whose observed types changed."""
    out: dict[str, dict[str, list[str]]] = {}
    for name in sorted(old.keys() | new.keys()):
        a = fields(old[name]) if name in old else {}
        b = fields(new[name]) if name in new else {}
        change = {
            "added": sorted(b.keys() - a.keys()),
            "removed": sorted(a.keys() - b.keys()),
            "retyped": sorted(p for p in a.keys() & b.keys() if a[p] != b[p]),
        }
        if any(change.values()):
            out[name] = change
    return out
