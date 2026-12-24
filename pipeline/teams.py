"""Canonical team names across every source. The maps live in leagues.py.

Canonical = the football-data.co.uk spelling, because data/*.csv and docs/*.json already use it.
An unknown name raises UnknownTeam, so a pipeline step that meets a new spelling fails loudly instead of
silently dropping or mis-joining a match.
"""
import re
import unicodedata

from leagues import LEAGUES


class UnknownTeam(ValueError):
    pass


TEAMS = {name: alts for lg in LEAGUES.values() for name, alts in lg.teams.items()}
CURRENT = LEAGUES["E0"].current          # EPL only, as before


def _key(name):
    text = unicodedata.normalize("NFKD", str(name).replace("\u2019", "'"))
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", text.strip()).casefold()


_LOOKUP = {}
for _canon, _alts in TEAMS.items():
    for _n in [_canon, *_alts]:
        k = _key(_n)
        if _LOOKUP.get(k, _canon) != _canon:
            raise RuntimeError(f"leagues.py: {_n!r} maps to both {_LOOKUP[k]!r} and {_canon!r}")
        _LOOKUP[k] = _canon


def canon(name, source=""):
    """Canonical name, or raise UnknownTeam."""
    try:
        return _LOOKUP[_key(name)]
    except KeyError:
        where = f" (source: {source})" if source else ""
        raise UnknownTeam(f"unknown team name {name!r}{where}; add it to pipeline/leagues.py") from None


def canon_pair(home, away, source=""):
    return canon(home, source), canon(away, source)