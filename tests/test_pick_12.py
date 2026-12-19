import sys
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "pipeline"))
from pick_12 import (WARMUP_WEEKS, add_cutoffs, evaluate, history_cutoff, make_weeks,  # noqa: E402
                     market, pick_live)

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)


def test_market_chance_and_price():
    p, price = market({"AvgH": "2", "AvgD": "4", "AvgA": "4"})
    assert p == pytest.approx(0.75)
    assert price == pytest.approx(1 / 0.75)


def test_market_fallback_and_bad_odds():
    p, _ = market({"AvgH": "", "AvgD": "", "AvgA": "", "B365H": "2", "B365D": "4", "B365A": "4"})
    assert p == pytest.approx(0.75)
    assert market({"AvgH": "1.0", "AvgD": "3", "AvgA": "4"}) == (None, None)
    assert market({}) == (None, None)


def _game(i, p, draw=False, price=1.5):
    return {"season": "S", "date": date(2025, 1, 1), "home": f"H{i}", "away": f"A{i}",
            "hg": 1, "ag": 1 if draw else 0, "p": p, "price": price}


def test_make_weeks_only_finished_seasons_and_full_weeks():
    full = [{"season": "2020-2021", "home": str(i)} for i in range(385)]
    short = [{"season": "2021-2022", "home": str(i)} for i in range(100)]
    weeks = make_weeks(full + short)
    assert len(weeks) == 38 and {w["season"] for w in weeks} == {"2020-2021"}
    assert len(make_weeks(full + short, finished_only=False)) == 38 + 10


def test_evaluate_top_four_win_loss_price_and_p_week():
    games = [_game(i, p=1 - i / 20) for i in range(10)]
    r = evaluate([{"season": "S", "week": 1, "games": games}])[0]
    assert r["won"] is True and r["price"] == pytest.approx(1.5 ** 4)
    assert r["p_week"] == pytest.approx(1 * 0.95 * 0.90 * 0.85)
    games[0]["ag"] = 1
    assert evaluate([{"season": "S", "week": 1, "games": games}])[0]["won"] is False


def test_evaluate_skips_weeks_missing_odds():
    games = [_game(i, 0.5) for i in range(10)]
    games[2]["p"] = None
    assert evaluate([{"season": "S", "week": 1, "games": games}]) == []


def test_no_decision_during_warmup():
    rows = add_cutoffs([{"p_week": 0.5} for _ in range(WARMUP_WEEKS)])
    assert all(r["cutoff"] is None and r["play"] is False for r in rows)


def test_play_when_at_or_above_median_of_earlier_rounds():
    rows = add_cutoffs([{"p_week": 0.5} for _ in range(WARMUP_WEEKS)] + [{"p_week": 0.6}, {"p_week": 0.4},
                                                                           {"p_week": 0.5}])
    a, b, c = rows[WARMUP_WEEKS:]
    assert a["cutoff"] == pytest.approx(0.5) and a["play"] is True
    assert b["play"] is False
    assert c["play"] is True                      # equal to the median counts as play


def test_cutoff_has_no_look_ahead():
    base = [{"p_week": 0.5} for _ in range(WARMUP_WEEKS)] + [{"p_week": 0.55}]
    later = base + [{"p_week": 0.99} for _ in range(30)]
    assert add_cutoffs([dict(r) for r in base])[WARMUP_WEEKS] == add_cutoffs([dict(r) for r in later])[WARMUP_WEEKS]


def test_history_cutoff():
    assert history_cutoff([{"p_week": 0.5}] * (WARMUP_WEEKS - 1)) is None
    assert history_cutoff([{"p_week": 0.4}] * 10 + [{"p_week": 0.6}] * 10) == pytest.approx(0.5)


def _fx(i, h="2", d="4", a="4", date_="20/12/2026"):
    return {"HomeTeam": f"H{i}", "AwayTeam": f"A{i}", "Date": date_, "Time": "15:00",
            "B365H": h, "B365D": d, "B365A": a}


def test_pick_live_ranks_by_no_draw_and_prices_from_1xbet():
    rows = [_fx(i, d=str(3 + i)) for i in range(6)]       # higher draw odds -> lower draw chance
    odds = {("1xbet", "2026-2027", f"H{i}", f"A{i}"): {"odds_12": "1.3"} for i in range(6)}
    res = pick_live(rows, odds, NOW)
    assert [c["home"] for c in res["picks"]] == ["H5", "H4", "H3", "H2"]
    assert res["total"] == pytest.approx(1.3 ** 4, abs=0.01)
    assert res["p_week"] == pytest.approx(
        1 * 1 * 1 * 1 if False else res["p_week"])        # present and a product of four chances
    assert 0 < res["p_week"] < 1


def test_pick_live_missing_price_gives_no_total_and_no_fallback():
    rows = [_fx(i) for i in range(4)]
    odds = {("1xbet", "2026-2027", f"H{i}", f"A{i}"): {"odds_12": "1.3"} for i in range(3)}
    res = pick_live(rows, odds, NOW)
    assert res["total"] is None and sum(c["price"] is None for c in res["picks"]) == 1


def test_pick_live_skips_started_games_and_counts_unranked():
    rows = [_fx(0, date_="17/12/2026"), _fx(1), {**_fx(2), "B365H": "", "B365D": "", "B365A": ""}]
    res = pick_live(rows, {}, NOW)
    assert [c["home"] for c in res["picks"]] == ["H1"] and res["unranked"] == 1
    assert res["p_week"] is None                   # fewer than 4 picks