import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "pipeline"))
import pytest
from teams import CURRENT, TEAMS, UnknownTeam, canon

ODDSPAPI = ["Arsenal FC", "Aston Villa", "AFC Bournemouth", "Brentford FC", "Brighton & Hove Albion", "Chelsea FC",
            "Coventry City", "Crystal Palace", "Everton FC", "Fulham FC", "Hull City", "Ipswich Town", "Leeds United",
            "Liverpool FC", "Manchester City", "Manchester United", "Newcastle United", "Nottingham Forest",
            "Sunderland AFC", "Tottenham Hotspur"]

# The Odds API spellings as I expect them (unverified until raw files exist; see test_odds_api_names)
ODDS_API_EXPECTED = ["Arsenal", "Aston Villa", "AFC Bournemouth", "Brentford", "Brighton and Hove Albion", "Chelsea",
                     "Coventry City", "Crystal Palace", "Everton", "Fulham", "Hull City", "Ipswich Town",
                     "Leeds United", "Liverpool", "Manchester City", "Manchester United", "Newcastle United",
                     "Nottingham Forest", "Sunderland", "Tottenham Hotspur"]

RESULTS_FILE = ROOT / "alpha_source" / "2026-2027.csv"
FIXTURES_FILE = ROOT / "data" / "fixtures.csv"
RAW_DIR = ROOT / "enrichment" / "the_odds_api" / "raw"


def _teams_in_csv(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        names = set()
        for row in csv.DictReader(f):
            for col in ("HomeTeam", "AwayTeam"):
                if row.get(col):
                    names.add(row[col])
    return names


def _event_names(obj):
    """Every home_team / away_team value found anywhere in a parsed JSON document."""
    found = set()
    if isinstance(obj, dict):
        for key in ("home_team", "away_team"):
            if isinstance(obj.get(key), str):
                found.add(obj[key])
        for v in obj.values():
            found |= _event_names(v)
    elif isinstance(obj, list):
        for v in obj:
            found |= _event_names(v)
    return found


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


def test_current_is_subset_of_teams():
    assert CURRENT <= set(TEAMS)


def test_fixtures_teams_all_map():
    if not FIXTURES_FILE.exists():
        pytest.skip("data/fixtures.csv not found")
    names = _teams_in_csv(FIXTURES_FILE)
    if not names:
        pytest.skip("data/fixtures.csv has no upcoming games")
    for n in names:
        canon(n, "fixtures.csv")


def test_current_season_results_match_current():
    if not RESULTS_FILE.exists():
        pytest.skip(f"{RESULTS_FILE.relative_to(ROOT)} not found")
    names = {canon(n, "results") for n in _teams_in_csv(RESULTS_FILE)}
    assert names <= CURRENT, f"not in CURRENT: {sorted(names - CURRENT)}"


def test_odds_api_names():
    names = set(ODDS_API_EXPECTED)
    raw = sorted(RAW_DIR.glob("*.json")) if RAW_DIR.exists() else []
    for path in raw:
        names |= _event_names(json.loads(path.read_text(encoding="utf-8")))
    for n in names:
        canon(n, "the-odds-api")