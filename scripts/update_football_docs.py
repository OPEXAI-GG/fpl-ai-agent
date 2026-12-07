"""Refresh the pinned football-docs FPL observations (needs network; run by hand).

uv run python scripts/update_football_docs.py <commit-sha>            # show what would change
uv run python scripts/update_football_docs.py <commit-sha> --write    # replace the pinned copy

Pin a full commit SHA, never a branch, so the copy is reproducible. The script prints the field
paths added, removed or retyped per FPL endpoint; read that before accepting a new copy, then run
the tests (tests/test_football_docs.py), which check our contracts and parsers against it.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import UTC, datetime

import httpx

from fpl_agent.data.football_docs import (
    OBSERVATIONS,
    REFERENCE_DIR,
    field_diff,
    load_observations,
    parse_observations,
    provenance,
    sha256,
)

RAW = "https://raw.githubusercontent.com/withqwerty/football-docs/{commit}/{path}"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("commit", help="full 40-character commit SHA of withqwerty/football-docs")
    ap.add_argument("--write", action="store_true", help="replace the pinned copy")
    args = ap.parse_args(argv)
    if not re.fullmatch(r"[0-9a-f]{40}", args.commit):
        ap.error("commit must be a full 40-character SHA")

    ref = REFERENCE_DIR
    prov = provenance(ref)
    entry = prov["files"][OBSERVATIONS]
    url = RAW.format(commit=args.commit, path=entry["upstream_path"])
    resp = httpx.get(url, timeout=30, follow_redirects=True)
    resp.raise_for_status()
    new = parse_observations(json.loads(resp.text))  # rejects a file in the wrong format

    diff = field_diff(load_observations(ref), new)
    print(json.dumps(diff, indent=2) if diff else "no field changes")
    if not args.write:
        return 0

    path = ref / OBSERVATIONS
    path.write_bytes(resp.content)
    prov.update(commit=args.commit, retrieved_at=datetime.now(UTC).date().isoformat())
    prov.pop("commit_date", None)  # unknown without the GitHub API; the SHA is the pin
    prov.pop("package_version", None)
    entry["sha256"] = sha256(path)
    (ref / "PROVENANCE.json").write_text(json.dumps(prov, indent=2) + "\n")
    print(f"wrote {path.name} at {args.commit[:12]}; check the upstream licence is still MIT")
    return 0


if __name__ == "__main__":
    sys.exit(main())
