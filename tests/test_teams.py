import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "pipeline"))
import pytest
from teams import CURRENT, UnknownTeam, canon

ODDSPAPI = ["Arsenal FC", "Aston Villa", "AFC Bournemouth", "Brentford FC", "Brighton & Hove Albion", "Chelsea FC",
            "Coventry City", "Crystal Palace", "Everton FC", "Fulham FC", "Hull City", "Ipswich Town", "Leeds United",
            "Liverpool FC", "Manchester City", "Manchester United", "Newcastle United", "Nottingham Forest",
            "Sunderland AFC", "Tottenham Hotspur"]


def test_oddspapi_covers_all_current_teams():
    assert {canon(n, "oddspapi") for n in ODDSPAPI} == CURRENT


def test_canonical_names_map_to_themselves():
    assert all(canon(n) == n for n in CURRENT)


def test_other_sources():
    assert canon("Wolverhampton Wanderers") == "Wolves"      # Highlightly
    assert canon("Newcastle") == "Newcastle"                 # API-Football
    assert canon("Nott\u2019m Forest") == "Nott'm Forest"    # curly apostrophe


def test_unknown_name_fails():
    with pytest.raises(UnknownTeam):
        canon("Real Madrid", "oddspapi")