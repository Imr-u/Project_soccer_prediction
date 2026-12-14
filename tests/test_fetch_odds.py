import sys
from datetime import datetime, timezone
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "pipeline"))
import pytest
import fetch_odds as fo

KICKOFF = datetime(2026, 12, 13, 14, 0, tzinfo=timezone.utc)
FETCHED = datetime(2026, 12, 11, 23, 0, tzinfo=timezone.utc)


def outcome(name, point, price):
    return {"name": name, "point": point, "price": price}


def sample_event():
    return {"bookmakers": [
        {"key": "onexbet", "markets": [
            {"key": "double_chance", "outcomes": [
                {"name": "Arsenal or Bournemouth", "price": 1.2},
                {"name": "Arsenal or Draw", "price": 1.1},
                {"name": "Draw or Bournemouth", "price": 3.0}]},
            {"key": "alternate_totals", "outcomes": [
                outcome("Under", 4.5, 1.21), outcome("Over", 4.5, 4.12), outcome("Under", 3.5, 1.5)]}]},
        {"key": "pinnacle", "markets": [
            {"key": "alternate_totals_corners", "outcomes": [
                outcome("Under", 11.0, 1.7), outcome("Over", 11.0, 2.2), outcome("Under", 11.5, 1.9)]}]},
        {"key": "marathonbet", "markets": [
            {"key": "alternate_totals", "outcomes": [outcome("Under", 4.5, 9.9)]}]}]}


def test_parse_event_maps_books_and_columns():
    p = fo.parse_event(sample_event())
    assert set(p) == {"1xbet", "pinnacle"}                       # marathonbet is ignored
    assert p["1xbet"] == {"odds_12": 1.2, "odds_u45": 1.21, "odds_o45": 4.12}
    assert p["pinnacle"] == {"odds_u11": 1.7, "odds_o11": 2.2}   # 11.5 is not used, only the 11.0 line


def test_double_chance_ignores_draw_outcomes():
    ev = {"bookmakers": [{"key": "onexbet", "markets": [{"key": "double_chance", "outcomes": [
        {"name": "Arsenal or Draw", "price": 1.1}, {"name": "Draw or Bournemouth", "price": 3.0}]}]}]}
    assert fo.parse_event(ev)["1xbet"] == {}


def test_row_has_every_column_and_the_corners_line():
    row = fo.make_row("2026-2027", "e1", KICKOFF, "Arsenal", "Bournemouth", FETCHED, {"odds_u11": 1.7})
    assert list(row) == fo.COLUMNS
    assert row["corners_line"] == 11.0 and row["odds_u45"] == "" and row["kickoff"] == "2026-12-13T14:00:00Z"
    blank = fo.make_row("2026-2027", "e1", KICKOFF, "Arsenal", "Bournemouth", FETCHED, {"odds_u45": 1.2})
    assert blank["corners_line"] == ""


def test_table_round_trip_and_sorting(tmp_path):
    path = tmp_path / "1xbet" / "2026-2027.csv"
    later = fo.make_row("2026-2027", "e2", datetime(2026, 12, 14, 20, 0, tzinfo=timezone.utc), "Hull", "Tottenham", FETCHED, {})
    first = fo.make_row("2026-2027", "e1", KICKOFF, "Arsenal", "Bournemouth", FETCHED, {"odds_u45": 1.21})
    fo.write_table(path, [later, first])
    rows = fo.read_table(path)
    assert [r["home"] for r in rows] == ["Arsenal", "Hull"] and rows[0]["odds_u45"] == "1.21"


def test_old_backfill_file_is_refused(tmp_path):
    path = tmp_path / "2026-2027.csv"
    path.write_text("kind,market,model\nbackfill,goals,baseline-v2\n")
    with pytest.raises(SystemExit):
        fo.read_table(path)


def test_upcoming_games_skips_started_and_other_leagues(tmp_path):
    fixtures = tmp_path / "fixtures.csv"
    fixtures.write_text("Div,Date,Time,HomeTeam,AwayTeam\n"
                        "E0,13/12/2026,14:00,Arsenal,Bournemouth\n"
                        "E0,12/12/2026,11:00,Fulham,Brentford\n"
                        "E1,13/12/2026,15:00,Arsenal,Bournemouth\n")
    now = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)
    games = fo.upcoming_games(fixtures, now)
    assert [(g["home"], g["away"], g["season"]) for g in games] == [("Arsenal", "Bournemouth", "2026-2027")]