import csv
import sys
from datetime import date, datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "pipeline"))
import make_corner_picks
import make_matches
import make_picks
import pick_12_round
import pooled

NOW = datetime(2027, 1, 1, 10, tzinfo=timezone.utc)
GAMES = [("F1", h, a) for h, a in (("Brest", "Lens"), ("Lille", "Lyon"), ("Nice", "Monaco"), ("Rennes", "Angers"))] + [
    ("SP1", h, a) for h, a in (("Betis", "Celta"), ("Getafe", "Sevilla"), ("Osasuna", "Elche"), ("Malaga", "Levante"))]


def fixtures(tmp_path):
    lines = ["Div,Date,Time,HomeTeam,AwayTeam,AvgH,AvgD,AvgA,Avg>2.5,Avg<2.5,src_1x2,src_ou25"]
    for i, (d, h, a) in enumerate(GAMES):
        lines.append(f"{d},02/01/2027,15:00,{h},{a},2.0,{3 + i / 10},3.5,{1.8 + i / 10},2.0,unibet,football-data")
    path = tmp_path / "fixtures_all.csv"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def read(path):
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def test_one_pool_across_leagues(tmp_path):
    fx = fixtures(tmp_path)
    make_picks.announce(NOW, fx, tmp_path / "picks_log.csv", results=[])
    make_corner_picks.announce(NOW, fx, tmp_path / "corner_picks_log.csv")
    pick_12_round.announce(NOW, 0.1, fx, tmp_path / "picks12_log.csv")
    for name, legs in (("picks_log", 5), ("corner_picks_log", 3), ("picks12_log", 4)):
        rows = read(tmp_path / f"{name}.csv")
        assert len(rows) == 8 and sum(r["picked"] == "1" for r in rows) == legs
        assert {r["league"] for r in rows} == {"F1", "SP1"}
    assert {r["source"] for r in read(tmp_path / "picks12_log.csv")} == {"unibet"}

    table = make_matches.build(NOW, tmp_path, odds={}, results=[], corners=[])
    assert len(table) == 8 and sum(r["corners"]["pick"] for r in table) == 3
    assert table[0]["corners"]["reference"] and table[0]["corners"]["chance"] is None


def test_old_log_gets_new_columns_without_changing_values(tmp_path):
    path = tmp_path / "log.csv"
    path.write_text("home,away\nArsenal,Chelsea\n", encoding="utf-8")
    pooled.append_log(path, ["home", "away", "league"], [{"home": "Lens", "away": "Nice", "league": "F1"}])
    assert read(path) == [{"home": "Arsenal", "away": "Chelsea", "league": ""},
                          {"home": "Lens", "away": "Nice", "league": "F1"}]


def test_announce_days():
    assert pooled.announce_day(NOW)
    assert not pooled.announce_day(NOW.replace(hour=6))
    assert not pooled.announce_day(NOW.replace(day=2))


def test_history_splits_weekend_and_midweek():
    m = [{"season": "s", "date": date(2027, 1, d), "p": 0.7} for d in (1, 5) for _ in range(8)]
    assert len(pooled.history_rounds(m)) == 2
