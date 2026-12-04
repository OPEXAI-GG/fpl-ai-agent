"""Point-in-time feature frames built from the football database.

Everything here is computed from rows strictly before the row being predicted (`shift` before any
rolling window), so a feature never contains information from the match it is used to predict.
"""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd

from fpl_agent.db.database import FootballDB
from fpl_agent.model.order import canonical

# the canonical order of player_gw_frame rows: chronological per player, fixtures in kickoff order
FRAME_KEYS = ("player_id", "season", "gw", "kickoff", "fixture_id")
# and of match_frame rows
MATCH_KEYS = ("match_id", "player_id", "team_id")

POSITION_CODE = {"GKP": 0, "DEF": 1, "MID": 2, "FWD": 3}
STAT_FIELDS = {
    "goals": "goals_scored", "assists": "assists", "xg": "expected_goals",
    "xa": "expected_assists", "cbit": "defensive_contribution", "saves": "saves",
    "yellow": "yellow_cards", "red": "red_cards", "own_goals": "own_goals",
    "pen_missed": "penalties_missed", "pen_saved": "penalties_saved",
    "conceded": "goals_conceded", "clean_sheet": "clean_sheets", "starts": "starts",
    "xp": "xP",
}  # fmt: skip


def _json(name: str) -> str:
    return f"TRY_CAST(json_extract_string(f.stats, '$.{name}') AS DOUBLE)"


def player_gw_frame(db: FootballDB, min_season: int | None = None, as_of=None) -> pd.DataFrame:
    """One row per player per fixture: minutes, event counts, official points, price, status.

    Sorted chronologically per player. Squad snapshots supply team, position and price; for the
    current season several snapshots exist per gameweek and the last one is used. With `as_of`
    (naive UTC) only snapshots observed by then are joined, so a squad row taken after a
    forecast's cutoff can never reach the history it is fitted on.
    """
    fields = ", ".join(f"{_json(src)} AS {col}" for col, src in STAT_FIELDS.items())
    sql = f"""
        SELECT f.player_id, f.season, f.gw, f.fixture_id, f.kickoff, f.minutes,
               f.total_points AS points, f.bps, f.bonus, {fields},
               s.team_id, s.position, s.now_cost AS price, s.status, s.chance_next AS chance
        FROM fpl_points_gw f
        LEFT JOIN (
            SELECT * FROM fpl_players_gw {"WHERE snapshot_at <= ?" if as_of is not None else ""}
            QUALIFY snapshot_at = max(snapshot_at) OVER (PARTITION BY season, gw, fpl_id)
        ) s ON s.season = f.season AND s.gw = f.gw AND s.fpl_id = f.fpl_id
        WHERE f.player_id IS NOT NULL
    """
    params: list = [as_of] if as_of is not None else []
    if min_season is not None:
        sql += " AND f.season >= ?"
        params.append(min_season)
    df = db.query(sql, params)
    if df.empty:
        return df
    df["started"] = np.where(df["starts"].notna(), df["starts"] > 0, df["minutes"] >= 60)
    df["started"] = df["started"].astype(bool)
    # a double gameweek has two rows per player: collapse nothing, keep fixture order
    return canonical(df, FRAME_KEYS)


def _prev_rolling(s: pd.Series, by: pd.Series, window: int) -> pd.Series:
    return s.groupby(by).transform(lambda x: x.shift(1).rolling(window, min_periods=1).mean())


def minutes_features(df: pd.DataFrame) -> pd.DataFrame:
    """Add form features for predicting a player's minutes in each row from earlier rows."""
    out = df.copy()
    g = out["player_id"]
    played = (out["minutes"] > 0).astype(float)
    started = out["started"].astype(float)
    for w in (3, 5, 10):
        out[f"m{w}"] = _prev_rolling(out["minutes"].astype(float), g, w)
        out[f"s{w}"] = _prev_rolling(started, g, w)
    out["p5"] = _prev_rolling(played, g, 5)
    # long-run view: everything before this row, exponentially weighted (~30 fixtures)
    out["s_all"] = started.groupby(g).transform(lambda x: x.shift(1).ewm(halflife=30).mean())
    out["m_all"] = (
        out["minutes"]
        .astype(float)
        .groupby(g)
        .transform(lambda x: x.shift(1).ewm(halflife=30).mean())
    )
    out["last_minutes"] = out.groupby("player_id")["minutes"].shift(1)
    out["last_started"] = started.groupby(g).shift(1)
    out["n_prev"] = out.groupby("player_id").cumcount().clip(upper=30)  # "how new", not "how old"
    out["n_prev_season"] = out.groupby(["player_id", "season"]).cumcount()
    prev_season = out.groupby("player_id")["season"].shift(1)
    out["first_of_season"] = (prev_season != out["season"]).astype(float)
    out["days_rest"] = (out["kickoff"] - out.groupby("player_id")["kickoff"].shift(1)).dt.days
    # consecutive zero-minute fixtures before this one (injury / dropped / not registered)
    zero = (out["minutes"] == 0).astype(int)
    prior_zero = zero.groupby(g).shift(1).fillna(0)
    run = prior_zero.groupby([g, (prior_zero == 0).groupby(g).cumsum()]).cumsum()
    out["zero_streak"] = run
    out["pos_code"] = out["position"].map(POSITION_CODE)
    team_pos_max = out.groupby(["season", "gw", "team_id", "position"])["price"].transform("max")
    out["price_vs_best"] = out["price"] - team_pos_max
    out["gw_number"] = out["gw"]
    return out


MINUTES_FEATURES = [
    "m3", "m5", "m10", "s3", "s5", "s10", "p5", "s_all", "m_all",
    "last_minutes", "last_started", "n_prev",
    "n_prev_season", "first_of_season", "days_rest", "zero_streak", "pos_code", "price",
    "price_vs_best", "gw_number",
]  # fmt: skip


MATCH_STATS = ("xG", "xA", "cbit", "cbirt", "goals", "assists", "yellow_cards", "red_cards")


def match_frame(db: FootballDB, source: str = "fotmob") -> pd.DataFrame:
    """One row per player per match from one detailed source (FotMob): minutes, per-match xG, xA
    and defensive-action counts, plus the team's own xG in that match (the exposure a player's
    attacking output is measured against)."""
    stats = ", ".join(
        f"max(CASE WHEN s.stat = '{k}' THEN s.value END) AS {k.lower()}" for k in MATCH_STATS
    )
    sql = f"""
        SELECT a.match_id, a.player_id, a.team_id, m.competition_id AS comp, m.season,
               m.match_date AS date, a.minutes, a.position, tm.xg_for AS team_xg, {stats}
        FROM appearances a
        JOIN matches m USING (match_id)
        LEFT JOIN player_match_stats s ON s.match_id = a.match_id AND s.player_id = a.player_id
              AND s.source = a.source
        LEFT JOIN team_match tm ON tm.match_id = a.match_id AND tm.team_id = a.team_id
              AND tm.source = a.source
        WHERE a.source = ? AND a.minutes IS NOT NULL
        GROUP BY ALL
        ORDER BY a.match_id, a.player_id, a.team_id
    """
    df = db.query(sql, [source])
    if not df.empty:
        df["date"] = pd.to_datetime(df["date"])
    return df


def fpl_match_frame(db: FootballDB, min_season: int = 2025) -> pd.DataFrame:
    """The same per-player per-match rows as `match_frame`, built from FPL's own match data
    (`fpl_points_gw.stats`): minutes, expected goals and assists, and the defensive-contribution
    counts (clearances, blocks and interceptions, tackles, recoveries). These come from the
    official FPL API, so they stay current when the unofficial detailed sources stop answering.

    The defensive counts exist from 2025/26, when FPL introduced them, hence `min_season`. A
    player's club comes from his FPL squad row nearest that gameweek, and must be one of the two
    clubs in the fixture. The team's xG is the sum of its players' FPL xG in that match."""
    sql = f"""
        SELECT mi.match_id, f.player_id, f.season, f.gw, m.competition_id AS comp,
               m.match_date AS date, m.home_team_id AS home, m.away_team_id AS away, f.minutes,
               {_json("expected_goals")} AS xg, {_json("expected_assists")} AS xa,
               {_json("clearances_blocks_interceptions")} AS cbi, {_json("tackles")} AS tackles,
               {_json("recoveries")} AS recoveries, {_json("goals_scored")} AS goals,
               {_json("assists")} AS assists, {_json("yellow_cards")} AS yellow_cards,
               {_json("red_cards")} AS red_cards
        FROM fpl_points_gw f
        JOIN match_ids mi ON mi.source = 'fpl' AND mi.source_id = CAST(f.fixture_id AS VARCHAR)
        JOIN matches m ON m.match_id = mi.match_id AND m.season = f.season
        WHERE f.season >= ? AND f.player_id IS NOT NULL AND f.minutes IS NOT NULL
    """
    cols = ["match_id", "player_id", "team_id", "comp", "season", "date", "minutes", "position",
            "team_xg", *[k.lower() for k in MATCH_STATS]]  # fmt: skip
    rows = db.query(sql, [min_season])
    if rows.empty:
        return pd.DataFrame(columns=cols)
    squads = db.query(
        "SELECT season, gw AS squad_gw, player_id, arg_max(team_id, snapshot_at) AS team_id, "
        "arg_max(position, snapshot_at) AS position FROM fpl_players_gw "
        "WHERE season >= ? AND player_id IS NOT NULL GROUP BY ALL",
        [min_season],
    )
    d = rows.merge(squads, on=["season", "player_id"])
    d = d[(d["team_id"] == d["home"]) | (d["team_id"] == d["away"])]
    d = d.assign(dist=(d["squad_gw"] - d["gw"]).abs(), later=d["squad_gw"] > d["gw"])
    d = d.sort_values(["match_id", "player_id", "dist", "later", "squad_gw"])
    d = d.drop_duplicates(["match_id", "player_id"]).copy()
    d["cbit"] = d["cbi"] + d["tackles"]  # FPL's DEF quantity
    d["cbirt"] = d["cbit"] + d["recoveries"]  # and the MID/FWD one
    d["team_xg"] = d.groupby(["match_id", "team_id"])["xg"].transform("sum")
    d["date"] = pd.to_datetime(d["date"])
    return canonical(d[cols].reset_index(drop=True), MATCH_KEYS)


def detail_frame(db: FootballDB, outage_from: date | None = None) -> pd.DataFrame:
    """Per-player per-match detail for the rate models: FotMob where it has the match, and FPL's
    own match data (`fpl_match_frame`) for the matches FotMob does not have. Each match comes
    from one source only, so a player's minutes are never counted twice.

    `outage_from` simulates FotMob going dark on that date (as it did in November 2026): its
    matches from then on are dropped, so FPL's data stands in for the Premier League and other
    competitions stop. Used by the outage ablation in `backtest`; None = everything stored."""
    fm = match_frame(db)
    if outage_from is not None and not fm.empty:
        fm = fm[fm["date"] < pd.Timestamp(outage_from)]
    fpl = fpl_match_frame(db)
    fpl = fpl[~fpl["match_id"].isin(set(fm["match_id"]))]
    if fpl.empty:
        return fm
    if fm.empty:
        return fpl
    return canonical(pd.concat([fm, fpl[fm.columns]], ignore_index=True), MATCH_KEYS)


def fpl_team_xg(db: FootballDB, min_season: int = 2025) -> pd.DataFrame:
    """Team xG per match from FPL's own match data (the sum of its players' xG): match_id,
    team_id, team_xg. Used for matches no other source has xG for."""
    d = fpl_match_frame(db, min_season)
    if d.empty:
        return pd.DataFrame(columns=["match_id", "team_id", "team_xg"])
    return d.drop_duplicates(["match_id", "team_id"])[["match_id", "team_id", "team_xg"]]
