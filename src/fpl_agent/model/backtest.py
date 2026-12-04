"""Point-in-time accuracy backtest for the projection stack.

For each gameweek the models see only what existed before its first kickoff (history up to the
previous gameweek, matches before that date), project the gameweek, and are scored against the
official points. The same rows are scored for two baselines: the player's average over his last
five fixtures, and FPL's own expected points (`xP`) where the archive has them. Results are
reported separately for GK, DEF, MID and FWD, as the plan requires.

The information cutoff of each gameweek is its deadline (FPL's, or 90 minutes before the first
kickoff when it was never recorded). Squad snapshots and bookmaker prices observed after it are
not used. Two things in a historical backtest are *not* point-in-time and are reported as
limitations (`limitations(results)`): archive (vaastav) squad rows are stamped at kickoff and
carry no availability, so every player is assumed available; and pre-match odds loaded by a
later backfill have an unknown publication time. Closing prices are never used.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from fpl_agent import pit
from fpl_agent.db.database import FootballDB
from fpl_agent.model import features, minutes, project, strength
from fpl_agent.model.simulate import SimConfig
from fpl_agent.rules import Rules


def actual_points(db: FootballDB, season: int) -> pd.DataFrame:
    return db.query(
        "SELECT player_id, gw, sum(total_points) AS actual, sum(minutes) AS minutes, "
        "count(*) AS fixtures FROM fpl_points_gw WHERE season = ? AND player_id IS NOT NULL "
        "GROUP BY player_id, gw", [season])  # fmt: skip


def projection_backtest(
    db: FootballDB,
    season: int,
    gws: list[int],
    cfg: SimConfig | None = None,
    refit_every: int = 6,
    rules: Rules | None = None,
    overlays_for=None,
    outage_from=None,
) -> pd.DataFrame:
    cfg = cfg or SimConfig(n=800)
    frame = features.player_gw_frame(db)
    pm_all = features.detail_frame(db, outage_from)
    matches = strength.load_matches(db, outage_from=outage_from)
    actual = actual_points(db, season).set_index(["player_id", "gw"])
    rules = rules or Rules.nearest(season)
    rows, model, fitted_at = [], None, None
    for gw in gws:
        fx = project.fixtures_for(db, season, [gw])
        if fx.empty:
            continue
        as_of = pd.Timestamp(fx["kickoff"].min()).date()
        history = frame[
            (frame["season"] < season) | ((frame["season"] == season) & (frame["gw"] < gw))
        ]
        if len(history) < 200:
            continue
        if model is None or fitted_at is None or gw - fitted_at >= refit_every:
            model, fitted_at = minutes.MinutesModel.fit(history), gw
        ratings = strength.fit_ratings(matches, as_of)
        cutoff = pit.deadline(db, season, gw).at
        try:
            proj = project.build_projection(
                db, season, [gw], as_of=as_of, cfg=cfg, rules=rules, minutes_model=model,
                ratings=ratings, frame=frame, pm=pm_all, pool_gw=gw, cutoff=cutoff,
                overlays=overlays_for(gw) if overlays_for else None,
            )  # fmt: skip
        except project.NoSquadSnapshot:
            continue  # nothing to score: the database has no squad rows for this gameweek
        f = proj.frame().set_index("player_id")
        hist5 = history.sort_values(["player_id", "season", "gw"]).groupby("player_id").tail(5)
        last5 = hist5.groupby("player_id")["points"].mean()
        xp = (
            frame[(frame["season"] == season) & (frame["gw"] == gw)]
            .groupby("player_id")["xp"]
            .sum(min_count=1)
        )
        for pid, r in f.iterrows():
            if (pid, gw) not in actual.index:
                continue
            a = actual.loc[(pid, gw)]
            rows.append({
                "player_id": pid, "gw": gw, "position": r["position"],
                "actual": a["actual"], "sim": r["xpts"],
                "last5": last5.get(pid, np.nan) * a["fixtures"],
                "fpl_xp": xp.get(pid, np.nan),
                "limitations": "; ".join(proj.limitations),
            })  # fmt: skip
    return pd.DataFrame(rows)


def limitations(results: pd.DataFrame) -> list[str]:
    """The point-in-time caveats behind a backtest's numbers, for the report."""
    if results.empty or "limitations" not in results:
        return []
    seen = sorted({x for v in results["limitations"].dropna() for x in str(v).split("; ") if x})
    return seen


def summarize(results: pd.DataFrame) -> pd.DataFrame:
    """MAE / RMSE / correlation / bias of each predictor, per position and overall."""
    out = []
    for pos, g in [*results.groupby("position"), ("ALL", results)]:
        for name in ("sim", "last5", "fpl_xp"):
            d = g.dropna(subset=[name])
            if len(d) < 20:
                continue
            err = d[name] - d["actual"]
            out.append({"position": pos, "predictor": name, "n": len(d),
                        "mae": err.abs().mean(), "rmse": float(np.sqrt((err**2).mean())),
                        "corr": float(np.corrcoef(d[name], d["actual"])[0, 1]),
                        "bias": err.mean()})  # fmt: skip
    return pd.DataFrame(out)


def _error(pred: pd.Series, actual: pd.Series, metric: str) -> float:
    err = pred - actual
    if metric == "mae":
        return float(err.abs().mean())
    if metric == "rmse":
        return float(np.sqrt((err**2).mean()))
    raise ValueError(f"unknown metric {metric!r}")


def paired_comparison(results: pd.DataFrame, metric: str = "rmse") -> pd.DataFrame:
    """The simulator against each baseline on the rows both scored (same player and
    gameweek), per position and overall, with how many rows each side had to drop: a predictor
    that is missing on hard rows cannot look better by skipping them."""
    out = []
    for pos, g in [*results.groupby("position"), ("ALL", results)]:
        for base in ("last5", "fpl_xp"):
            both = g.dropna(subset=["sim", base, "actual"])
            out.append({"position": pos, "baseline": base, "n_common": len(both),
                        "n_sim_only": int((g["sim"].notna() & g[base].isna()).sum()),
                        "n_baseline_only": int((g["sim"].isna() & g[base].notna()).sum()),
                        "metric": metric,
                        "sim": _error(both["sim"], both["actual"], metric) if len(both) else None,
                        "baseline_value": _error(both[base], both["actual"], metric)
                        if len(both) else None})  # fmt: skip
    return pd.DataFrame(out)


def beats_baselines(
    results: pd.DataFrame, metric: str = "rmse", min_rows: int = 20
) -> dict[str, bool]:
    """Per position: does the simulator beat each baseline on `metric` (lower is better),
    judged only on the rows both predicted? Comparisons with fewer than `min_rows` common rows
    are left out. Takes the per-row `results`, not `summarize`'s aggregates, which are computed
    on different rows for each predictor."""
    if "predictor" in results:
        raise TypeError("beats_baselines needs the per-row results, not summarize()'s output")
    verdict = {}
    for r in paired_comparison(results, metric).itertuples():
        if r.n_common >= min_rows:
            verdict[f"{r.position}:{r.baseline}"] = bool(r.sim < r.baseline_value)
    return verdict


def outage_ablation(db: FootballDB, season: int, gws: list[int], outage_from,
                    cfg: SimConfig | None = None, refit_every: int = 6) -> dict:  # fmt: skip
    """What losing FotMob and Understat costs: the same backtest twice with the same seed, once
    on everything stored and once as if both sources had stopped on `outage_from` (FPL's own
    match data standing in for the Premier League, other competitions stopping). Scored on the
    identical player-gameweeks; uncertainty is a standard error over per-gameweek mean
    differences (players in one gameweek share fixtures, so rows are not independent)."""
    cfg = cfg or SimConfig(n=600)
    full = projection_backtest(db, season, gws, cfg, refit_every)
    cut = projection_backtest(db, season, gws, cfg, refit_every, outage_from=outage_from)
    if full.empty or cut.empty:
        return {"status": "unavailable", "reason": "no gameweeks could be back-tested"}
    m = full.merge(cut[["player_id", "gw", "sim"]], on=["player_id", "gw"],
                   suffixes=("_full", "_outage"))  # fmt: skip
    m["d_abs"] = (m["sim_outage"] - m["actual"]).abs() - (m["sim_full"] - m["actual"]).abs()
    m["d_sq"] = (m["sim_outage"] - m["actual"]) ** 2 - (m["sim_full"] - m["actual"]) ** 2
    weekly = m.groupby("gw")[["d_abs", "d_sq"]].mean()
    n = len(weekly)

    def stat(col: str) -> dict:
        mean = float(weekly[col].mean())
        se = float(weekly[col].std(ddof=1) / np.sqrt(n)) if n > 1 else None
        return {"mean": round(mean, 4), "se": None if se is None else round(se, 4)}

    mae = {k: float((m[f"sim_{k}"] - m["actual"]).abs().mean()) for k in ("full", "outage")}
    d = stat("d_abs")
    worse = d["se"] is not None and d["mean"] > 2 * d["se"]
    return {
        "status": "ok", "season": season, "gameweeks": [int(g) for g in weekly.index],
        "outage_from": str(outage_from), "rows": int(len(m)), "samples": cfg.n,
        "mae_full": round(mae["full"], 4), "mae_outage": round(mae["outage"], 4),
        "mae_difference": d, "squared_error_difference": stat("d_sq"),
        "by_position": {p: round(float(g["d_abs"].mean()), 4)
                        for p, g in m.groupby("position")},
        "verdict": ("losing the sources costs accuracy (more than 2 SE)" if worse else
                    "no accuracy loss established (within 2 SE)"),
    }  # fmt: skip
