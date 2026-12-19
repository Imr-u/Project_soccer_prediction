import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "pipeline"))
from make_combo_data import build_games  # noqa: E402
from pick_model import RatingState  # noqa: E402

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)


def fx(home="Arsenal", away="Chelsea", date="20/12/2026", time="15:00", **odds):
    return {"HomeTeam": home, "AwayTeam": away, "Date": date, "Time": time, **odds}


def snap(fetched_at, **cols):
    return {"fetched_at": fetched_at, **cols}


def test_empty_fixtures():
    assert build_games([], {}, RatingState(), NOW) == []


def test_prices_mapped_and_probability_present():
    odds = {("1xbet", "2026-2027", "Arsenal", "Chelsea"):
            snap("2026-12-18T10:00:00Z", odds_u45="1.35", odds_12="1.30"),
            ("pinnacle", "2026-2027", "Arsenal", "Chelsea"):
            snap("2026-12-18T10:00:00Z", odds_u11="1.90")}
    g = build_games([fx(B365H="2", B365D="4", B365A="4")], odds, RatingState(), NOW)[0]
    assert (g["u45"], g["o12"], g["corners"]) == (1.35, 1.30, 1.90)
    assert 0 < g["p_u45"] < 1
    assert g["p_o12"] is None and g["p_corners"] is None
    assert g["p_no_draw_market"] == pytest.approx(0.75)
    assert g["age_hours"]["1xbet"] == 2.0 and g["stale"] is False


def test_missing_snapshot_and_blank_price_are_none():
    odds = {("1xbet", "2026-2027", "Arsenal", "Chelsea"): snap("2026-12-18T10:00:00Z", odds_u45="", odds_12="1.3")}
    g = build_games([fx()], odds, RatingState(), NOW)[0]
    assert g["u45"] is None and g["o12"] == 1.3 and g["corners"] is None
    assert g["age_hours"]["pinnacle"] is None and g["p_no_draw_market"] is None


def test_stale_flag_after_24_hours():
    odds = {("1xbet", "2026-2027", "Arsenal", "Chelsea"): snap("2026-12-16T10:00:00Z", odds_u45="1.3")}
    assert build_games([fx()], odds, RatingState(), NOW)[0]["stale"] is True


def test_started_games_are_dropped_and_sorted_by_kickoff():
    rows = [fx("A", "B", "21/12/2026"), fx("C", "D", "17/12/2026"), fx("E", "F", "20/12/2026")]
    games = build_games(rows, {}, RatingState(), NOW)
    assert [g["home"] for g in games] == ["E", "A"]


def test_iso_date_and_missing_time():
    g = build_games([fx(date="2026-12-20", time="")], {}, RatingState(), NOW)
    assert len(g) == 1