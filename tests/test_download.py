import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "pipeline"))
import pytest
import update_fixtures
import update_results
from leagues import LEAGUES

HEAD = "Div,Date,Time,HomeTeam,AwayTeam,FTHG,FTAG,FTR\n"


def row(div, home, away, result="1,0,H"):
    return f"{div},09/01/2027,15:00,{home},{away},{result}\n"


@pytest.mark.parametrize("div", LEAGUES)
def test_results_and_fixtures_per_league(div, tmp_path):
    a, b, c = sorted(LEAGUES[div].current)[:3]
    results = (HEAD + row(div, a, b)).encode()
    assert update_results.update_season("2026-2027", "2627", tmp_path, lambda u: results, div) == "updated"
    fixtures = (HEAD + row(div, a, b, ",,") + row(div, a, c, ",,")).encode()
    update_fixtures.update_fixtures(tmp_path / "2026-2027.csv", tmp_path, lambda u: fixtures, div)
    name = "fixtures.csv" if div == "E0" else f"fixtures_{div}.csv"
    text = (tmp_path / name).read_text(encoding="utf-8")
    assert f"{a},{c}" in text and f"{a},{b}" not in text       # played game dropped


def test_unknown_team_writes_nothing(tmp_path):
    raw = (HEAD + row("D1", "Not A Club", "Augsburg")).encode()
    with pytest.raises(ValueError):
        update_results.update_season("2026-2027", "2627", tmp_path, lambda u: raw, "D1")
    assert not list(tmp_path.iterdir())


def test_one_league_failing_does_not_stop_the_others(monkeypatch):
    done = []

    def fake(season, code, dest_dir, league):
        if league == "E0":
            raise RuntimeError("boom")
        done.append(league)

    monkeypatch.setattr(update_results, "update_season", fake)
    assert update_results.main() == 1
    assert done == [d for d in LEAGUES if d != "E0"]