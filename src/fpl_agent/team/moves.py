"""Transfers you have already saved this gameweek, typed as text: "Konsa > Hill, Palmer > Wirtz".

FPL lists a gameweek's transfers publicly only after its deadline, so a plan made between your
moves and the deadline starts from the wrong squad unless it is told. This turns the typed moves
into a correction (the same record a screenshot read or `team correct` makes): the public squad
with each player out replaced by the player in, the bank after the moves, and the free transfers
left. It is stored with the other reads and merged by the planner. Nothing is sent to FPL.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime

from fpl_agent.team.observation import Observation, SeenPlayer
from fpl_agent.team.public import PublicView

POS = {1: "GKP", 2: "DEF", 3: "MID", 4: "FWD"}


class MovesError(ValueError):
    """The typed moves can't be applied (unknown or ambiguous name, not in the squad...)."""


def _key(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]", "", s.lower())


def parse_moves(text: str) -> list[tuple[str, str]]:
    """'Konsa > Hill, Palmer -> Wirtz' -> [('Konsa', 'Hill'), ('Palmer', 'Wirtz')]."""
    out = []
    for part in re.split(r"[,;\n]+", text or ""):
        part = part.strip()
        if not part:
            continue
        pair = re.split(r"\s*(?:->|=>|>|→)\s*", part)
        if len(pair) != 2 or not all(p.strip() for p in pair):
            raise MovesError(f"write each move as 'out > in', got {part!r}")
        out.append((pair[0].strip(), pair[1].strip()))
    return out


def _find(name: str, elements: list[dict], teams: dict[int, str], within: set[int] | None):
    """One element by web name, full name or 'Name (CLUB)'; restricted to `within` if given."""
    m = re.fullmatch(r"(.+?)\s*\(([A-Za-z]{3})\)", name.strip())
    club = m.group(2).upper() if m else None
    k = _key(m.group(1) if m else name)
    pool = [e for e in elements if within is None or e["id"] in within]
    if club:
        pool = [e for e in pool if teams.get(e["team"]) == club]
    for match in (
        lambda e: _key(e.get("web_name", "")) == k,
        lambda e: _key(f"{e.get('first_name', '')}{e.get('second_name', '')}") == k,
        lambda e: _key(e.get("second_name", "")) == k,
        lambda e: k and k in _key(f"{e.get('first_name', '')}{e.get('second_name', '')}"),
    ):
        hits = [e for e in pool if match(e)]
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            opts = ", ".join(f"{h['web_name']} ({teams.get(h['team'], '?')})" for h in hits[:5])
            first = f"{hits[0]['web_name']} ({teams.get(hits[0]['team'], '?')})"
            raise MovesError(
                f"{name!r} matches several players: {opts}; add the club, e.g. '{first}'"
            )
    where = "in your squad" if within is not None else "in FPL"
    raise MovesError(f"no player called {name!r} {where}")


def moves_observation(
    public: PublicView,
    bootstrap: dict,
    moves: list[tuple[str, str]],
    now: datetime,
    season: int,
    free_transfers: int | None = None,
    bank: int | None = None,
) -> Observation:
    """The public squad with `moves` applied, as a correction for this gameweek. `bank` (tenths)
    defaults to the public bank plus the estimated sale prices less the buying prices;
    `free_transfers` to the reconstructed estimate less the moves (never below 0)."""
    if not moves:
        raise MovesError("no moves given")
    elements = bootstrap["elements"]
    by_id = {e["id"]: e for e in elements}
    teams = {t["id"]: t["short_name"] for t in bootstrap.get("teams", [])}
    squad = list(public.squad)
    bought: dict[int, int] = {}
    for out_name, in_name in moves:
        out = _find(out_name, elements, teams, set(squad))
        same = [e for e in elements if e["element_type"] == out["element_type"]]
        try:  # a name shared across positions: the one that can replace him
            inn = _find(in_name, same, teams, None)
        except MovesError:
            inn = _find(in_name, elements, teams, None)
        if inn["id"] in squad:
            raise MovesError(f"{inn['web_name']} is already in your squad")
        if inn["element_type"] != out["element_type"]:
            pos = POS[out["element_type"]]
            raise MovesError(
                f"{out['web_name']} ({pos}) can only be replaced by a {pos}, not {inn['web_name']}"
            )
        squad[squad.index(out["id"])] = inn["id"]
        bought[inn["id"]] = int(inn["now_cost"])
        bought.pop(out["id"], None)
    sold = [e for e in public.squad if e not in squad]
    note = f"moves typed for GW{public.gameweek}: " + ", ".join(f"{a} > {b}" for a, b in moves)
    if bank is None:
        bank = (
            public.bank
            + sum(public.sell.get(e, by_id[e]["now_cost"]) for e in sold)
            - sum(bought.values())
        )
        note += "; bank worked out from estimated selling prices"
        if bank < 0:
            raise MovesError(f"these moves cost £{-bank / 10:.1f}m more than you have")
    if free_transfers is None:
        free_transfers = max(0, public.ft_estimate - len(moves))
        note += "; free transfers left estimated"
    players = [
        SeenPlayer(name=by_id[e]["web_name"], position=POS[by_id[e]["element_type"]],
                   club=teams.get(by_id[e]["team"]), element=e, price=bought.get(e))
        for e in squad
    ]  # fmt: skip
    return Observation(
        kind="correction", entry=public.entry, season=season, gameweek=public.gameweek,
        observed_at=now, players=players, bank=bank, free_transfers=min(free_transfers, 5),
        transfers_made=len(moves), note=note,
    )  # fmt: skip


__all__ = ["MovesError", "moves_observation", "parse_moves"]
