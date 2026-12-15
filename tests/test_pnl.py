import csv, json, sys
from datetime import datetime, timezone
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "pipeline"))
import pnl

HEAD = ["kind", "market", "model", "batch_id", "home", "away", "bookmaker", "price", "price_source",
        "closing_price", "closing_over_price"]
NOW = datetime(2026, 12, 12, tzinfo=timezone.utc)


def row(home, price, kind="backfill", closing="", closing_over="", market="goals", model="m", batch="w1"):
    return {"kind": kind, "market": market, "model": model, "batch_id": batch, "home": home, "away": "X",
            "bookmaker": "1xbet", "price": price, "price_source": "1h",
            "closing_price": closing, "closing_over_price": closing_over}


def setup(tmp_path, goal_weeks, rows, corner_weeks=()):
    (tmp_path / "docs").mkdir()
    folder = tmp_path / "enrichment/odds_api/backfill/1xbet"
    folder.mkdir(parents=True)
    (tmp_path / "docs/picks.json").write_text(json.dumps({"weeks": list(goal_weeks)}))
    (tmp_path / "docs/corners.json").write_text(json.dumps({"weeks": list(corner_weeks)}))
    with open(folder / "2026-2027.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=HEAD)
        w.writeheader()
        w.writerows(rows)


def week(status, results, odds=None, model="m", line=None, wid="w1"):
    w = {"id": wid, "model": model, "status": status, "picks": [
        {"home": h, "away": "X", "result": r, "date": "2026-12-01", "corners": None,
         "odds": odds[i] if odds else None} for i, (h, r) in enumerate(results)]}
    if line is not None:
        w["line"] = line
    return w


def run(tmp_path, goal_weeks, rows, corner_weeks=()):
    setup(tmp_path, goal_weeks, rows, corner_weeks)
    return pnl.build(tmp_path, "1xbet", NOW)


def test_won_accumulator_and_clv(tmp_path):
    legs, weeks, problems, _ = run(tmp_path, [week("won", [("A", "under"), ("B", "under")])],
                                   [row("A", 1.5, closing=1.4), row("B", 2.0, closing=2.0)])
    assert not problems and weeks[0]["acc_odds"] == 3.0 and weeks[0]["profit"] == 2.0
    s = pnl.summarize(legs, weeks)
    assert s["legs"]["roi"] == 0.75 and round(s["legs"]["clv_mean"], 4) == 0.0357
    assert s["legs"]["clv_novig_n"] == 0                      # no closing Over given


def test_novig_clv_zero_when_close_is_fair_and_equal(tmp_path):
    legs, _, _, _ = run(tmp_path, [week("won", [("A", "under")])], [row("A", 2.0, closing=2.0, closing_over=2.0)])
    assert abs(legs[0]["clv_novig"]) < 1e-9


def test_novig_clv_with_margin_at_close(tmp_path):
    # closing 1.8 / 2.2: implied 0.5556 / 0.4545, fair Under 0.55 -> 2.0 * 0.55 - 1 = 0.10
    legs, _, _, _ = run(tmp_path, [week("won", [("A", "under")])], [row("A", 2.0, closing=1.8, closing_over=2.2)])
    assert abs(legs[0]["clv_novig"] - 0.10) < 1e-9


def test_lost_week_is_minus_one_even_if_unpriced(tmp_path):
    _, weeks, problems, _ = run(tmp_path, [week("lost", [("A", "under"), ("B", "over")])], [row("A", 1.5, closing=1.4)])
    assert not problems and weeks[0]["profit"] == -1.0 and weeks[0]["acc_odds"] is None


def test_won_week_with_missing_price_is_unpriced(tmp_path):
    _, weeks, _, _ = run(tmp_path, [week("won", [("A", "under"), ("B", "under")])], [row("A", 1.5, closing=1.4)])
    assert weeks[0]["unpriced"] and weeks[0]["profit"] is None


def test_void_leg_is_odds_one(tmp_path):
    _, weeks, _, _ = run(tmp_path, [week("void", [("A", "under"), ("B", "void")])], [row("A", 1.5, closing=1.4)])
    assert weeks[0]["acc_odds"] == 1.5 and weeks[0]["profit"] == 0.5


def test_announce_price_beats_backfill(tmp_path):
    legs, _, _, _ = run(tmp_path, [week("won", [("A", "under")])],
                        [row("A", 1.5, closing=1.4), row("A", 1.6, kind="announce")])
    assert legs[0]["price"] == 1.6


def test_status_mismatch_is_an_error(tmp_path):
    _, _, problems, _ = run(tmp_path, [week("won", [("A", "over")])], [row("A", 1.5, closing=1.4)])
    assert problems


def test_verified_low_corner_count_does_not_warn(tmp_path):
    cw = {"id": "w1", "model": "corners-v1", "line": 11.5, "status": "won", "picks": [
        {"home": "Nott'm Forest", "away": "Chelsea", "date": "2026-11-27", "result": "under", "corners": 3, "odds": None}]}
    _, _, problems, warnings = run(tmp_path, [], [], [cw])
    assert not problems and warnings == []


def test_snapshot_price_is_used_for_a_new_round(tmp_path):
    legs, weeks, _, _ = run(tmp_path, [week("won", [("A", "under"), ("B", "under")], odds=[1.4, 1.5])], [])
    assert [l["price"] for l in legs] == [1.4, 1.5] and legs[0]["price_source"] == "snapshot"
    assert weeks[0]["acc_odds"] == 2.1 and weeks[0]["book"] == "1xbet"
    assert pnl.summarize(legs, weeks)["legs"]["priced_from_snapshot"] == 2


def test_snapshot_price_beats_backfill(tmp_path):
    legs, _, _, _ = run(tmp_path, [week("won", [("A", "under")], odds=[1.6])], [row("A", 1.5, closing=1.4)])
    assert legs[0]["price"] == 1.6


def test_corners_v2_push_leg_is_odds_one_and_week_wins(tmp_path):
    cw = week("won", [("A", "under"), ("B", "push"), ("C", "under")], odds=[1.7, 1.9, 1.6], model="corners-v2", line=11.0, wid="c1")
    legs, weeks, problems, _ = run(tmp_path, [], [], [cw])
    assert not problems and weeks[0]["book"] == "pinnacle"
    assert [l["price"] for l in legs] == [1.7, 1.0, 1.6]          # the push ignores the 1.9 and counts as 1.0
    assert weeks[0]["acc_odds"] == 2.72 and weeks[0]["profit"] == 1.72


def test_all_push_week_is_void_with_zero_profit(tmp_path):
    cw = week("void", [("A", "push"), ("B", "push"), ("C", "push")], odds=[1.7, 1.9, 1.6], model="corners-v2", line=11.0, wid="c1")
    _, weeks, problems, _ = run(tmp_path, [], [], [cw])
    assert not problems and weeks[0]["status"] == "void" and weeks[0]["profit"] == 0.0


def test_corners_v2_never_uses_the_1xbet_backfill(tmp_path):
    cw = week("won", [("A", "under")], odds=[None], model="corners-v2", line=11.0, wid="c1")
    legs, weeks, _, _ = run(tmp_path, [], [row("A", 2.0, market="corners", model="corners-v2", batch="c1")], [cw])
    assert legs[0]["price"] is None and weeks[0]["unpriced"]


def test_pinnacle_priced_corners_are_kept_separate_from_1xbet_totals(tmp_path):
    old = week("won", [("A", "under"), ("B", "under"), ("C", "under")], model="corners-v1", line=11.5, wid="c0")
    new = week("won", [("A", "under"), ("B", "under"), ("C", "under")], odds=[1.7, 1.9, 1.6], model="corners-v2", line=11.0, wid="c1")
    rows = [row(h, 1.5, market="corners", model="corners-v1", batch="c0") for h in "ABC"]
    legs, weeks, problems, warnings = run(tmp_path, [], rows, [old, new])
    out = pnl.build_output(legs, weeks, warnings, NOW)
    assert not problems
    assert out["markets"]["corners"]["accumulators"]["profit"] == 2.375          # the 1xbet-priced round only
    assert out["proxy"]["corners"]["book"] == "pinnacle" and out["proxy"]["corners"]["accumulators"]["profit"] == 4.168
    assert out["models"]["corners-v1"]["price_book"] == "1xbet" and out["models"]["corners-v2"]["price_book"] == "pinnacle"


def test_push_is_excluded_from_hit_rate_but_counted_as_a_refund(tmp_path):
    cw = week("lost", [("A", "under"), ("B", "push"), ("C", "over")], odds=[1.7, 1.9, 1.6], model="corners-v2", line=11.0, wid="c1")
    legs, weeks, _, _ = run(tmp_path, [], [], [cw])
    s = pnl.summarize(legs, weeks)["legs"]
    assert s["pushed"] == 1 and s["hit_rate"] == 0.5 and s["profit"] == -0.3