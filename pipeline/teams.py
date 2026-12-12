"""Canonical team names across every source.

Canonical = the football-data.co.uk spelling, because data/*.csv and docs/*.json already use it.
Other sources (OddsPapi, Highlightly, API-Football) are mapped onto it. An unknown name raises
UnknownTeam, so a pipeline step that meets a new spelling fails loudly instead of silently
dropping or mis-joining a match.
"""
import re


class UnknownTeam(ValueError):
    pass


# canonical -> other spellings seen in OddsPapi / Highlightly / API-Football
TEAMS = {
    "Arsenal": ["Arsenal FC"],
    "Aston Villa": [],
    "Bournemouth": ["AFC Bournemouth"],
    "Brentford": ["Brentford FC"],
    "Brighton": ["Brighton & Hove Albion", "Brighton and Hove Albion"],
    "Burnley": ["Burnley FC"],
    "Chelsea": ["Chelsea FC"],
    "Coventry": ["Coventry City"],
    "Crystal Palace": [],
    "Everton": ["Everton FC"],
    "Fulham": ["Fulham FC"],
    "Hull": ["Hull City"],
    "Ipswich": ["Ipswich Town"],
    "Leeds": ["Leeds United"],
    "Leicester": ["Leicester City"],
    "Liverpool": ["Liverpool FC"],
    "Luton": ["Luton Town"],
    "Man City": ["Manchester City"],
    "Man United": ["Manchester United", "Manchester Utd"],
    "Newcastle": ["Newcastle United"],
    "Norwich": ["Norwich City"],
    "Nott'm Forest": ["Nottingham Forest", "Nottm Forest"],
    "Sheffield United": ["Sheffield Utd"],
    "Southampton": ["Southampton FC"],
    "Sunderland": ["Sunderland AFC"],
    "Tottenham": ["Tottenham Hotspur", "Spurs"],
    "Watford": ["Watford FC"],
    "West Brom": ["West Bromwich Albion"],
    "West Ham": ["West Ham United"],
    "Wolves": ["Wolverhampton Wanderers", "Wolverhampton"],
}

# the 20 clubs in the 2026-27 data
CURRENT = {"Arsenal", "Aston Villa", "Bournemouth", "Brentford", "Brighton", "Chelsea", "Coventry",
           "Crystal Palace", "Everton", "Fulham", "Hull", "Ipswich", "Leeds", "Liverpool", "Man City",
           "Man United", "Newcastle", "Nott'm Forest", "Sunderland", "Tottenham"}


def _key(name):
    return re.sub(r"\s+", " ", str(name).replace("\u2019", "'").strip()).casefold()


_LOOKUP = {}
for _canon, _alts in TEAMS.items():
    for _n in [_canon, *_alts]:
        k = _key(_n)
        if _LOOKUP.get(k, _canon) != _canon:
            raise RuntimeError(f"teams.py: {_n!r} maps to both {_LOOKUP[k]!r} and {_canon!r}")
        _LOOKUP[k] = _canon


def canon(name, source=""):
    """Canonical name, or raise UnknownTeam."""
    try:
        return _LOOKUP[_key(name)]
    except KeyError:
        where = f" (source: {source})" if source else ""
        raise UnknownTeam(f"unknown team name {name!r}{where}; add it to pipeline/teams.py") from None


def canon_pair(home, away, source=""):
    return canon(home, source), canon(away, source)