import csv
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "pipeline"))
from build_fixtures import build, window_end

NOW = datetime(2027, 1, 1, 18, tzinfo=timezone.utc)          # a Friday
ENV = {"THE_ODDS_API_KEY": "a", "THE_ODDS_API_KEY_2": "b"}


def event(eid, home, away, when="2027-01-02T15:00:00Z"):
    return {"id": eid, "home_team": home, "away_team": away, "commence_time": when}


def fake_api(calls):
    def get(path, key, **params):
        calls.append(path)
        head = {"x-requests-remaining": "400"}
        if "ligue_one" not in path:
            return [], head
        if path.endswith("/events"):
            return [event("x", "Brest", "Marseille"), event("y", "Lens", "Paris Saint Germain"),
                    event("late", "Lyon", "Nice", "2027-01-09T15:00:00Z")], head
        outcomes = [{"name": "Brest", "price": 3.0}, {"name": "Draw", "price": 3.4},
                    {"name": "Marseille", "price": 2.2}]
        totals = [{"name": "Over", "price": 1.9, "point": 2.5}, {"name": "Under", "price": 1.9, "point": 2.5}]
        game = event("x", "Brest", "Marseille")
        game["bookmakers"] = [{"key": "unibet", "markets": [{"key": "h2h", "outcomes": outcomes},
                                                            {"key": "totals", "outcomes": totals}]}]
        return [game], head
    return get


def rows(tmp_path):
    with open(tmp_path / "fixtures_all.csv", encoding="utf-8", newline="") as f:
        return {r["HomeTeam"]: r for r in csv.DictReader(f)}


def test_window():
    assert window_end(NOW).strftime("%a %d") == "Tue 05"
    assert window_end(datetime(2027, 1, 5, 14, tzinfo=timezone.utc)).strftime("%a %d") == "Fri 08"


def test_football_data_first_then_unibet_once(tmp_path):
    (tmp_path / "fixtures_F1.csv").write_text(
        "Div,Date,Time,HomeTeam,AwayTeam,AvgH,AvgD,AvgA,Avg>2.5,Avg<2.5\n"
        "F1,02/01/2027,15:00,Lens,Paris SG,2.8,3.3,2.4,1.8,2.0\n", encoding="utf-8")
    calls = []
    assert build(NOW, tmp_path, fake_api(calls), ENV) == 0
    got = rows(tmp_path)
    assert set(got) == {"Brest", "Lens"}                       # next week's game is left out
    assert got["Lens"]["src_1x2"] == "football-data" and got["Lens"]["AvgH"] == "2.8"
    assert got["Brest"]["src_1x2"] == "unibet" and got["Brest"]["Avg>2.5"] == "1.9"
    calls.clear()
    build(NOW, tmp_path, fake_api(calls), ENV)
    assert all(c.endswith("/events") for c in calls)           # nothing paid for twice


def test_failed_league_keeps_its_rows(tmp_path):
    build(NOW, tmp_path, fake_api([]), ENV)

    def broken(path, key, **params):
        raise RuntimeError("down")

    assert build(NOW, tmp_path, broken, ENV) == 1
    assert "Brest" in rows(tmp_path)