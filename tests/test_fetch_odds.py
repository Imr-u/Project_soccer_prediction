import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "pipeline"))

import pytest

import fetch_odds as fo

KICKOFF = datetime(2026, 12, 13, 14, 0, tzinfo=timezone.utc)
FETCHED = datetime(2026, 12, 11, 23, 0, tzinfo=timezone.utc)
NOW = datetime(2026, 12, 13, 9, 0, tzinfo=timezone.utc)
GAME = {"season": "2026-2027", "kickoff": KICKOFF, "home": "Arsenal", "away": "Bournemouth"}
KEY = ("2026-2027", "Arsenal", "Bournemouth")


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
    assert row["retried_at"] == row["fetched_at"] and row["filled_at"] == ""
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


def test_table_without_retry_columns_is_upgraded_on_read(tmp_path):
    path = tmp_path / "2026-2027.csv"
    path.write_text(",".join(fo.OLD_COLUMNS) + "\n"
                    "2026-2027,e1,2026-12-13T14:00:00Z,Arsenal,Bournemouth,2026-12-11T23:00:00Z,1.2,,,,,\n")
    row = fo.read_table(path)[0]
    assert row["retried_at"] == "2026-12-11T23:00:00Z" and row["filled_at"] == "" and row["odds_12"] == "1.2"


def test_upcoming_games_skips_started_and_other_leagues(tmp_path):
    fixtures = tmp_path / "fixtures.csv"
    fixtures.write_text("Div,Date,Time,HomeTeam,AwayTeam\n"
                        "E0,13/12/2026,14:00,Arsenal,Bournemouth\n"
                        "E0,12/12/2026,11:00,Fulham,Brentford\n"
                        "E1,13/12/2026,15:00,Arsenal,Bournemouth\n")
    now = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)
    games = fo.upcoming_games(fixtures, now)
    assert [(g["home"], g["away"], g["season"]) for g in games] == [("Arsenal", "Bournemouth", "2026-2027")]


# ---------- retries ----------

def pair(when, onexbet, pinnacle):
    return {"1xbet": fo.make_row("2026-2027", "e1", KICKOFF, "Arsenal", "Bournemouth", when, onexbet),
            "pinnacle": fo.make_row("2026-2027", "e1", KICKOFF, "Arsenal", "Bournemouth", when, pinnacle)}


def test_fill_row_fills_blanks_only_and_never_overwrites():
    row = fo.make_row("2026-2027", "e1", KICKOFF, "Arsenal", "Bournemouth", FETCHED, {"odds_12": 1.3})
    later = FETCHED + timedelta(hours=5)
    filled = fo.fill_row(row, {"odds_12": 9.9, "odds_u45": 1.25, "odds_u11": 1.6}, later)
    assert sorted(filled) == ["odds_u11", "odds_u45"]
    assert row["odds_12"] == 1.3                                  # already filled: untouched
    assert row["odds_u45"] == 1.25 and row["corners_line"] == 11.0
    assert row["filled_at"] == "2026-12-12T04:00:00Z" and row["fetched_at"] == "2026-12-11T23:00:00Z"


def test_fill_row_with_nothing_new_only_moves_retried_at():
    row = fo.make_row("2026-2027", "e1", KICKOFF, "Arsenal", "Bournemouth", FETCHED, {"odds_12": 1.3})
    assert fo.fill_row(row, {"odds_12": 1.4}, FETCHED + timedelta(hours=5)) == []
    assert row["filled_at"] == "" and row["retried_at"] == "2026-12-12T04:00:00Z" and row["odds_12"] == 1.3


def test_missing_markets_only_for_the_prices_we_use():
    have = pair(FETCHED, {"odds_12": 1.3}, {})
    assert fo.missing_markets(have) == ["alternate_totals", "alternate_totals_corners"]
    full = pair(FETCHED, {"odds_12": 1.3, "odds_u45": 1.2}, {"odds_u11": 1.6})
    assert fo.missing_markets(full) == []                         # 1xbet never has corners: not chased


def test_plan_new_game_gets_all_markets():
    jobs = fo.plan([GAME], {}, NOW)
    assert jobs[0]["markets"] == fo.MARKETS and jobs[0]["event_id"] is None


def test_plan_retry_waits_four_hours():
    due = {KEY: pair(NOW - timedelta(hours=5), {"odds_12": 1.3}, {})}
    soon = {KEY: pair(NOW - timedelta(hours=3), {"odds_12": 1.3}, {})}
    job = fo.plan([GAME], due, NOW)[0]
    assert job["event_id"] == "e1" and job["markets"] == ["alternate_totals", "alternate_totals_corners"]
    assert fo.plan([GAME], soon, NOW) == []


def test_plan_skips_complete_games():
    full = {KEY: pair(NOW - timedelta(hours=9), {"odds_12": 1.3, "odds_u45": 1.2}, {"odds_u11": 1.6})}
    assert fo.plan([GAME], full, NOW) == []


def test_plan_puts_new_games_before_retries():
    other = {"season": "2026-2027", "kickoff": KICKOFF + timedelta(days=1), "home": "Hull", "away": "Leeds"}
    due = {KEY: pair(NOW - timedelta(hours=5), {"odds_12": 1.3}, {})}
    jobs = fo.plan([GAME, other], due, NOW)
    assert [j["game"]["home"] for j in jobs] == ["Hull", "Arsenal"]


def raw(eid, stamp, books, root):
    d = root / "enrichment" / "the_odds_api" / "raw"
    d.mkdir(parents=True, exist_ok=True)
    data = {"home_team": "Arsenal", "away_team": "Chelsea", "commence_time": "2026-12-20T15:00:00Z", "bookmakers": books}
    (d / f"{eid}_{stamp}.json").write_text(json.dumps(data), encoding="utf-8")


def test_reparse_merges_later_responses_without_overwriting(tmp_path):
    dc = lambda price: {"key": "onexbet", "markets": [{"key": "double_chance", "outcomes": [
        {"name": "Arsenal or Chelsea", "price": price}]}]}
    raw("e1", "20261218T100000Z", [dc(1.3)], tmp_path)
    raw("e1", "20261219T060000Z", [dc(9.9),
                                   {"key": "onexbet", "markets": [{"key": "alternate_totals", "outcomes": [
                                       outcome("Under", 4.5, 1.25)]}]},
                                   {"key": "pinnacle", "markets": [{"key": "alternate_totals_corners", "outcomes": [
                                       outcome("Under", 11.0, 1.6)]}]}], tmp_path)
    odds_dir = tmp_path / "alpha_source" / "odds"
    assert fo.reparse(tmp_path, odds_dir) == 0
    one = fo.read_table(odds_dir / "1xbet" / "2026-2027.csv")[0]
    pin = fo.read_table(odds_dir / "pinnacle" / "2026-2027.csv")[0]
    assert one["odds_12"] == "1.3" and one["odds_u45"] == "1.25"      # first price kept, blank filled
    assert one["fetched_at"] == "2026-12-18T10:00:00Z" and one["filled_at"] == "2026-12-19T06:00:00Z"
    assert pin["odds_u11"] == "1.6" and pin["corners_line"] == "11.0"