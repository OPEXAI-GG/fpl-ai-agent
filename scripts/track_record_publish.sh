#!/usr/bin/env bash
# Upload every JSON file in $1 to the public `track-record` release. Commitments (digests) are
# uploaded before their deadline; revealed forecasts after it. GitHub stamps each asset's upload
# time, which is the public evidence of when a commitment existed. Existing files are kept as
# they are (a commitment is never replaced), so a re-run cannot rewrite history.
set -euo pipefail
dir="${1:-data_cache/commitments}"
shopt -s nullglob
files=("$dir"/*.json)
if [ ${#files[@]} -eq 0 ]; then echo "nothing to publish"; exit 0; fi
gh release view track-record >/dev/null 2>&1 || gh release create track-record \
  --title "Forecast track record" \
  --notes "Commitments (SHA-256 digests) of every issued forecast, uploaded before the deadline, and the forecasts themselves after it. Check one with: fpl-agent track-record verify --file <forecast json>."
have="$(gh release view track-record --json assets --jq '.assets[].name')"
for f in "${files[@]}"; do
  name="$(basename "$f")"
  if grep -qxF "$name" <<<"$have"; then echo "kept $name"; continue; fi
  gh release upload track-record "$f"
  echo "uploaded $name"
done
