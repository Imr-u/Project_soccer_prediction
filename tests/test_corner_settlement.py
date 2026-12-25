import sys
from datetime import date, datetime, timezone
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "pipeline"))
import corner_model as cm
import validate_corner_picks as v

NOW = datetime(2026, 12, 20, tzinfo=timezone.utc)
HOMES = ["A", "B", "C"]


def row(model, home, rank):
    return {"batch_id": "b1", "model": model, "announced_at": "2026-12-12T10:00:00Z", "season": "2026-2027",
            "date": "2026-12-13", "time": "14:00", "home": home, "away": "X", "p_over25": "0.5",
            "rank": str(rank), "picked": "1"}


def run(model, corners):
    rows = [row(model, h, i + 1) for i, h in enumerate(HOMES)]
    res = [{"season": "2026-2027", "home": h, "away": "X", "corners": c} for h, c in zip(HOMES, corners)]
    return v.evaluate(rows, res, NOW)[0]


def test_settle_under_11_0():
    assert [cm.settle(c, 11.0) for c in (10, 11, 12)] == ["under", "push", "over"]


def test_settle_under_11_5_never_pushes():
    assert [cm.settle(c, 11.5) for c in (11, 12)] == ["under", "over"]


def test_v2_week_with_a_push_still_wins():
    w = run("corners-v2", [8, 11, 9])
    assert w["status"] == "won" and w["line"] == 11.0
    assert [p["result"] for p in w["picks"]] == ["under", "push", "under"]


def test_v2_week_where_every_leg_is_refunded_is_void():
    assert run("corners-v2", [11, 11, 11])["status"] == "void"


def test_v2_week_with_one_over_is_lost():
    assert run("corners-v2", [8, 12, 9])["status"] == "lost"


def test_v2_week_with_an_unplayed_leg_is_pending():
    assert run("corners-v2", [8, None, 9])["status"] == "pending"


def test_v1_rounds_keep_the_11_5_rule():
    w = run("corners-v1", [8, 11, 11])
    assert w["status"] == "won" and w["line"] == 11.5
    assert [p["result"] for p in w["picks"]] == ["under", "under", "under"]


def test_unknown_model_is_a_log_problem():
    rows = [row("corners-v9", h, i + 1) for i, h in enumerate(HOMES)]
    assert any("unknown model" in p for p in v.check_log(rows))


def test_backtest_uses_the_current_line():
    games = [{"season": "2026-2027", "date": date(2026, 12, 12), "home": f"H{i}", "away": "X", "corners": c,
              "p_over25": 0.40 + 0.01 * i} for i, c in enumerate([10, 8, 9, 12, 12, 12, 12, 12])]
    bt = cm.backtest(games)
    assert bt["model_leg_push_pct"] == 0.0 and bt["model_weeks_won_pct"] == 100.0 and bt["model_leg_hit_pct"] == 100.0