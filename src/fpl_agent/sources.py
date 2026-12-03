"""Health of every data source, from the ingest log the database already keeps.

Each source has a tier and a freshness limit. FPL is critical: without it there is nothing to
plan on. Everything else is optional, and the model degrades without it (FotMob and Understat
have been unavailable since November 2026; FPL's own per-match statistics stand in for Premier
League matches). The view answers "how old is each input, and does that matter?" in one place,
for the operator, the website's model page and a workflow gate.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from fpl_agent import pit
from fpl_agent.db.database import FootballDB


@dataclass(frozen=True)
class Source:
    name: str
    critical: bool
    max_age_h: float  # older than this = stale
    feeds: str  # what it is used for
    fallback: str


SOURCES = (
    Source("fpl", True, 26, "players, prices, flags, fixtures, official points and per-match "
           "xG/xA/defensive counts", "none: plans stop"),
    Source("football-data", False, 24 * 8, "Premier League and Championship results",
           "FPL results for the Premier League"),
    Source("understat", False, 24 * 8, "shot-level xG in the top five leagues",
           "FPL per-match xG for the Premier League"),
    Source("fotmob", False, 24 * 8, "match detail in 15 competitions (incl. Europe, cups)",
           "FPL per-match stats for the Premier League; other competitions stop updating"),
    Source("vaastav", False, 24 * 400, "FPL history before 2026/27 (archive)",
           "history already in the database"),
    Source("oddsapi", False, 24 * 8, "bookmaker prices blended into team goal rates",
           "results and xG alone"),
)  # fmt: skip


def health(db: FootballDB, now: datetime | None = None) -> list[dict]:
    now_u = pit.utc(now or datetime.now(UTC))
    last = {
        r[0]: (pit.utc(r[1]), int(r[2] or 0))
        for r in db.con.execute(
            "SELECT source, max(run_at), sum(rows) FILTER (WHERE run_at >= ? - INTERVAL 30 DAY) "
            "FROM ingest_log WHERE rows > 0 GROUP BY source",
            [now_u],
        ).fetchall()  # fmt: skip
    }
    out = []
    for s in SOURCES:
        at, rows = last.get(s.name, (None, 0))
        age = None if at is None else (now_u - at).total_seconds() / 3600
        state = "never" if at is None else "stale" if age > s.max_age_h else "fresh"
        out.append({"source": s.name, "critical": s.critical, "state": state,
                    "last_rows_at": at, "age_hours": None if age is None else round(age, 1),
                    "rows_30d": rows, "max_age_hours": s.max_age_h, "feeds": s.feeds,
                    "fallback": s.fallback})  # fmt: skip
    return out


def format_health(rows: list[dict]) -> str:
    lines = ["source         state   age     tier      fallback"]
    for r in rows:
        age = (
            "-"
            if r["age_hours"] is None
            else (
                f"{r['age_hours']:.0f}h" if r["age_hours"] < 72 else f"{r['age_hours'] / 24:.0f}d"
            )
        )
        tier = "critical" if r["critical"] else "optional"
        lines.append(f"{r['source']:<14} {r['state']:<7} {age:<7} {tier:<9} {r['fallback']}")
    bad = [r["source"] for r in rows if r["state"] != "fresh" and r["critical"]]
    lines.append("CRITICAL SOURCE NOT FRESH: " + ", ".join(bad) if bad else
                 "critical sources fresh")  # fmt: skip
    return "\n".join(lines)
