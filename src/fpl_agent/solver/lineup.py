"""Exhaustive lineup search for one gameweek: every legal starting XI with every bench order, and
every vice-captain, scored in the simulated worlds with FPL's automatic substitutions.

The planner chooses the XI and bench from expected points with fixed bench weights. That is a
good approximation, but it does not see who covers whom: a starter likely to miss out is worth
less when no one on the bench can replace him, and a bench order matters only in the worlds where
a starter does not play. Here each candidate lineup is played out in the same sampled worlds as
FPL would score it: a starter with no minutes is replaced by the first bench player in priority
order who played and keeps the formation legal (the goalkeeper only by the bench goalkeeper), and
the vice-captain takes the armband only when the captain plays no minutes.

A 2-5-5-3 squad has at most 550 legal XIs (2 goalkeepers x the outfield combinations of the
allowed formations), each with 3! orders of the outfield bench: 3,300 lineups, all evaluated.
The captain is left to the caller's strategy (`decide.captain_choice`); the search then picks
the vice who adds most behind that captain.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass, field

import numpy as np

from fpl_agent.model.project import Projection
from fpl_agent.rules import Rules

MAX_WORLDS = 2000  # worlds used per lineup (the first N samples; enough to rank lineups)


@dataclass
class LineupResult:
    xi: list[int]
    bench: list[int]  # outfield bench in priority order, then the bench goalkeeper
    captain: int
    vice: int
    xp: float  # mean simulated points with auto-subs and captaincy (no hits)
    lineups: int  # legal XI x bench orders evaluated
    vice_options: int  # vice-captains evaluated behind the captain
    worlds: int
    ranked: list[dict] = field(default_factory=list)  # best lineups, for the report


def legal_xis(squad: list[int], position: dict[int, str], rules: Rules,
              avoid: frozenset[int] = frozenset()) -> list[tuple[int, ...]]:  # fmt: skip
    """Every formation-legal XI from the squad (goalkeeper first), leaving out `avoid` players
    when that still leaves at least one legal XI."""
    lo, hi = rules["squad"]["formation_min"], rules["squad"]["formation_max"]
    n_start = rules["squad"]["starting"]

    def build(pool: list[int]) -> list[tuple[int, ...]]:
        by = {k: [p for p in pool if position[p] == k] for k in ("GKP", "DEF", "MID", "FWD")}
        out = []
        for nd in range(lo["DEF"], hi["DEF"] + 1):
            for nm in range(lo["MID"], hi["MID"] + 1):
                nf = n_start - 1 - nd - nm
                if not lo["FWD"] <= nf <= hi["FWD"]:
                    continue
                for g in by["GKP"]:
                    for d in itertools.combinations(by["DEF"], nd):
                        for m in itertools.combinations(by["MID"], nm):
                            for f in itertools.combinations(by["FWD"], nf):
                                out.append((g, *d, *m, *f))
        return out

    preferred = build([p for p in squad if p not in avoid])
    return preferred if preferred else build(squad)


class _Worlds:
    """Points and minutes of the squad in the sampled worlds of one gameweek."""

    def __init__(self, proj: Projection, squad: list[int], g: int, max_worlds: int) -> None:
        rows = {pid: i for i, pid in enumerate(proj.player_ids)}
        idx = [rows[p] for p in squad]
        n = min(max_worlds, proj.points.shape[2])
        self.pts = np.asarray(proj.points[idx, g, :n], dtype=np.float64)  # (squad, worlds)
        self.played = np.asarray(proj.minutes[idx, g, :n]) > 0
        self.slot = {p: i for i, p in enumerate(squad)}
        self.n = n


def _play(w: _Worlds, xi, bench_out, bench_gk, position, rules) -> np.ndarray:
    """(worlds, 11) squad slots of the final XI after automatic substitutions."""
    lo, hi = rules["squad"]["formation_min"], rules["squad"]["formation_max"]
    final = np.tile(np.array([w.slot[p] for p in xi]), (w.n, 1))
    count = {k: np.full(w.n, sum(position[p] == k for p in xi)) for k in ("DEF", "MID", "FWD")}
    used = {b: np.zeros(w.n, bool) for b in bench_out}
    gk_used = np.zeros(w.n, bool)
    for j, p in enumerate(xi):
        need = ~w.played[w.slot[p]]
        if position[p] == "GKP":
            if bench_gk is not None:
                take = need & w.played[w.slot[bench_gk]] & ~gk_used
                final[:, j] = np.where(take, w.slot[bench_gk], final[:, j])
                gk_used |= take
            continue
        for b in bench_out:
            ok = need & w.played[w.slot[b]] & ~used[b]
            a, c = position[p], position[b]
            if a != c:  # the swap must keep the formation legal
                ok &= (count[a] - 1 >= lo[a]) & (count[c] + 1 <= hi[c])
                count[a] = count[a] - ok
                count[c] = count[c] + ok
            final[:, j] = np.where(ok, w.slot[b], final[:, j])
            used[b] |= ok
            need &= ~ok
    return final


def _score(w: _Worlds, final: np.ndarray, captain: int, vice: int, mult: int) -> np.ndarray:
    base = np.take_along_axis(w.pts.T, final, axis=1).sum(axis=1)
    c, v = w.slot[captain], w.slot[vice]  # both start; the vice takes over only at 0 minutes
    armband = np.where(w.played[c], w.pts[c], np.where(w.played[v], w.pts[v], 0.0))
    return base + (mult - 1) * armband


def search(proj: Projection, squad: list[int], rules: Rules, g: int = 0,
           avoid: frozenset[int] = frozenset(), captain: int | None = None, mult: int = 2,
           max_worlds: int = MAX_WORLDS, keep: int = 5) -> LineupResult:  # fmt: skip
    """Best XI and bench order for gameweek index `g`, scored in the simulated worlds.

    While lineups are compared the armband goes to the XI's best expected scorer (vice the
    second), so the comparison is about who starts and who covers; `captain`, when given, is then
    kept if he starts, and every other starter is tried as vice behind him."""
    pos = dict(zip(proj.meta["player_id"].astype(int), proj.meta["position"], strict=True))
    w = _Worlds(proj, squad, g, max_worlds)
    mean = w.pts.mean(axis=1)
    xp = {p: float(mean[w.slot[p]]) for p in squad}
    gks = [p for p in squad if pos[p] == "GKP"]
    best: tuple[float, tuple, tuple, int | None] | None = None
    ranked: list[tuple[float, tuple, tuple, int | None]] = []
    n = 0
    for xi in legal_xis(squad, pos, rules, avoid):
        bench = [p for p in squad if p not in xi]
        bench_gk = next((p for p in bench if p in gks), None)
        outfield = [p for p in bench if p not in gks]
        top = sorted(xi, key=lambda p: -xp[p])
        for order in itertools.permutations(outfield):
            n += 1
            final = _play(w, xi, order, bench_gk, pos, rules)
            s = float(_score(w, final, top[0], top[1], mult).mean())
            ranked.append((s, xi, order, bench_gk))
            if best is None or s > best[0]:
                best = (s, xi, order, bench_gk)
    assert best is not None, "a squad always has a legal XI"
    ranked.sort(key=lambda r: -r[0])
    _, xi, order, bench_gk = best
    final = _play(w, xi, order, bench_gk, pos, rules)
    cap = captain if captain in xi else max(xi, key=lambda p: xp[p])
    vices = [(float(_score(w, final, cap, v, mult).mean()), -xp[v], v) for v in xi if v != cap]
    total, _, vice = max(vices)
    return LineupResult(
        xi=list(xi), bench=[*order, *([bench_gk] if bench_gk is not None else [])],
        captain=cap, vice=vice, xp=total, lineups=n, vice_options=len(vices), worlds=w.n,
        ranked=[{"xp": round(s, 2), "xi": list(x), "bench": [*o, *([gk] if gk else [])]}
                for s, x, o, gk in ranked[:keep]],
    )  # fmt: skip


def simulated_points(proj: Projection, squad: list[int], xi: list[int], bench: list[int],
                     captain: int, vice: int, rules: Rules, g: int = 0, mult: int = 2,
                     max_worlds: int = MAX_WORLDS) -> float:  # fmt: skip
    """Mean simulated points of a given lineup (auto-subs and captaincy), for comparisons."""
    pos = dict(zip(proj.meta["player_id"].astype(int), proj.meta["position"], strict=True))
    w = _Worlds(proj, squad, g, max_worlds)
    gk = next((p for p in bench if pos[p] == "GKP"), None)
    out = [p for p in bench if pos[p] != "GKP"]
    return float(_score(w, _play(w, xi, out, gk, pos, rules), captain, vice, mult).mean())


def best_vice(proj: Projection, squad: list[int], xi: list[int], bench: list[int], captain: int,
              rules: Rules, g: int = 0, mult: int = 2,
              max_worlds: int = MAX_WORLDS) -> tuple[int, int]:  # fmt: skip
    """(vice, options tried): the starter whose armband cover adds most behind `captain`."""
    pos = dict(zip(proj.meta["player_id"].astype(int), proj.meta["position"], strict=True))
    w = _Worlds(proj, squad, g, max_worlds)
    gk = next((p for p in bench if pos[p] == "GKP"), None)
    final = _play(w, xi, [p for p in bench if pos[p] != "GKP"], gk, pos, rules)
    mean = w.pts.mean(axis=1)
    vices = [(float(_score(w, final, captain, v, mult).mean()), float(mean[w.slot[v]]), v)
             for v in xi if v != captain]  # fmt: skip
    return max(vices)[2], len(vices)
