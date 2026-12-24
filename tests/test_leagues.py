import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "pipeline"))
import pytest
from leagues import LEAGUES
from teams import canon

SIZES = {"E0": 20, "D1": 18, "F1": 18, "SP1": 20, "I1": 20}


@pytest.mark.parametrize("div", LEAGUES)
def test_league_entry(div):
    lg = LEAGUES[div]
    assert lg.div == div and lg.markets and set(lg.old) <= set(lg.teams)
    assert len(lg.current) == SIZES.get(div, len(lg.current))
    for name, alts in lg.teams.items():
        assert {canon(n) for n in [name, *alts]} == {name}


def test_no_club_in_two_leagues():
    names = [n for lg in LEAGUES.values() for n in lg.teams]
    assert len(names) == len(set(names))