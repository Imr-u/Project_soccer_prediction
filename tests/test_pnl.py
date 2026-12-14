import csv, json, sys
from datetime import datetime, timezone
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "pipeline"))
import pnl

HEAD = ["kind", "market", "model", "batch_id", "home", "away", "bookmaker", "price", "price_source",
        "closing_price", "closing_over_price"]
NOW = datetime(2026, 12, 12, tzinfo=timezone.utc)


def setup(tmp_path, weeks, prices):
    """prices: (kind, home, price, closing, closing_over) tuples, written to the archived backfill folder."""
    (tmp_path / "docs").mkdir()
    folder = tmp_path / "enrichment/odds_api/backfill/1xbet"
    folder.mkdir(parents=True)
    (tmp_path / "docs/picks.json").write_text(json.dumps({"weeks": weeks}))
    (tmp_path / "docs/corners.json").write_text(json.dumps({"weeks": []}))
    with open(folder / "2026-2027.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=HEAD)
        w.writeheader()
        for kind, home, price, close, close_over in prices:
            w.writerow({"kind": kind, "market": "goals", "model": "m", "batch_id": "w1", "home": home, "away": "X",
                        "bookmaker": "1xbet", "price": price, "price_source": "1h",
                        "closing_price": close, "closing_over_price": close_over})


def week(status, results):
    return {"id": "w1", "model": "m", "status": status,
            "picks": [{"home": h, "away": "X", "result": r, "date": "2026-12-01", "corners": None} for h, r in results]}


def run(tmp_path, weeks, prices):
    setup(tmp_path, weeks, prices)
    return pnl.build(tmp_path, "1xbet", NOW)


def test_won_accumulator_and_clv(tmp_path):
    legs, weeks, problems, _ = run(tmp_path, [week("won", [("A", "under"), ("B", "under")])],
                                   [("backfill", "A", 1.5, 1.4, ""), ("backfill", "B", 2.0, 2.0, "")])
    assert not problems and weeks[0]["acc_odds"] == 3.0 and weeks[0]["profit"] == 2.0
    s = pnl.summarize(legs, weeks)
    assert s["legs"]["roi"] == 0.75 and round(s["legs"]["clv_mean"], 4) == 0.0357
    assert s["legs"]["clv_novig_n"] == 0                      # no closing Over given


def test_novig_clv_zero_when_close_is_fair_and_equal(tmp_path):
    legs, _, _, _ = run(tmp_path, [week("won", [("A", "under")])], [("backfill", "A", 2.0, 2.0, 2.0)])
    assert abs(legs[0]["clv_novig"]) < 1e-9


def test_novig_clv_with_margin_at_close(tmp_path):
    # closing 1.8 / 2.2: implied 0.5556 / 0.4545, fair Under 0.55 -> 2.0 * 0.55 - 1 = 0.10
    legs, _, _, _ = run(tmp_path, [week("won", [("A", "under")])], [("backfill", "A", 2.0, 1.8, 2.2)])
    assert abs(legs[0]["clv_novig"] - 0.10) < 1e-9


def test_lost_week_is_minus_one_even_if_unpriced(tmp_path):
    _, weeks, problems, _ = run(tmp_path, [week("lost", [("A", "under"), ("B", "over")])],
                                [("backfill", "A", 1.5, 1.4, "")])
    assert not problems and weeks[0]["profit"] == -1.0 and weeks[0]["acc_odds"] is None


def test_won_week_with_missing_price_is_unpriced(tmp_path):
    _, weeks, _, _ = run(tmp_path, [week("won", [("A", "under"), ("B", "under")])], [("backfill", "A", 1.5, 1.4, "")])
    assert weeks[0]["unpriced"] and weeks[0]["profit"] is None


def test_void_leg_is_odds_one(tmp_path):
    _, weeks, _, _ = run(tmp_path, [week("void", [("A", "under"), ("B", "void")])], [("backfill", "A", 1.5, 1.4, "")])
    assert weeks[0]["acc_odds"] == 1.5 and weeks[0]["profit"] == 0.5


def test_announce_price_beats_backfill(tmp_path):
    legs, _, _, _ = run(tmp_path, [week("won", [("A", "under")])],
                        [("backfill", "A", 1.5, 1.4, ""), ("announce", "A", 1.6, 1.4, "")])
    assert legs[0]["price"] == 1.6


def test_status_mismatch_is_an_error(tmp_path):
    _, _, problems, _ = run(tmp_path, [week("won", [("A", "over")])], [("backfill", "A", 1.5, 1.4, "")])
    assert problems


def test_verified_low_corner_count_does_not_warn(tmp_path):
    setup(tmp_path, [], [])
    corners = {"weeks": [{"id": "w1", "model": "corners-v1", "status": "won", "picks": [
        {"home": "Nott'm Forest", "away": "Chelsea", "date": "2026-11-27", "result": "under", "corners": 3}]}]}
    (tmp_path / "docs/corners.json").write_text(json.dumps(corners))
    _, _, problems, warnings = pnl.build(tmp_path, "1xbet", NOW)
    assert not problems and warnings == []