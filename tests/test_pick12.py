import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "pipeline"))
from pick_12_round import announce, read_log  # noqa: E402
from pnl import build  # noqa: E402
from update_results import LEAGUE  # noqa: E402
from validate_picks_12 import check_log, evaluate, summarize  # noqa: E402

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
FX_HEADER = "Div,Date,Time,HomeTeam,AwayTeam,B365H,B365D,B365A\n"


def write_fixtures(path, n=10, date="20/12/2026"):
    lines = [f"{LEAGUE},{date},15:00,H{i},A{i},2.0,{3 + i},4.0" for i in range(n)]   # higher i = fewer draws
    path.write_text(FX_HEADER + "\n".join(lines) + "\n", encoding="utf-8")


def test_announce_picks_top_four_and_logs_all_games(tmp_path):
    fx, log = tmp_path / "fx.csv", tmp_path / "log.csv"
    write_fixtures(fx)
    assert announce(NOW, 0.0, fx, log) == "announced"
    rows = read_log(log)
    assert len(rows) == 10 and sum(r["picked"] == "1" for r in rows) == 4
    assert {r["home"] for r in rows if r["picked"] == "1"} == {"H6", "H7", "H8", "H9"}
    assert rows[0]["verdict"] == "PLAY" and rows[0]["batch_id"] == "2026-12-20" and rows[0]["short"] == "0"
    assert announce(NOW, 0.0, fx, log) == "none"                  # nothing new: no second announcement
    assert len(read_log(log)) == 10


@pytest.mark.parametrize("cutoff,verdict", [(None, "NONE"), (0.99, "SKIP"), (0.01, "PLAY")])
def test_verdict(tmp_path, cutoff, verdict):
    fx, log = tmp_path / "fx.csv", tmp_path / "log.csv"
    write_fixtures(fx)
    announce(NOW, cutoff, fx, log)
    assert read_log(log)[0]["verdict"] == verdict


def test_too_few_games_and_started_games(tmp_path):
    fx, log = tmp_path / "fx.csv", tmp_path / "log.csv"
    write_fixtures(fx, n=5)
    assert announce(NOW, 0.5, fx, log) == "none" and not log.exists()
    write_fixtures(fx, n=10, date="17/12/2026")                   # all kicked off already
    assert announce(NOW, 0.5, fx, log) == "skipped" and not log.exists()


def _log(verdict="PLAY", draw_on=None):
    rows = []
    for i in range(10):
        picked = i < 4
        rows.append({"batch_id": "2026-12-20", "model": "picks12-v1", "announced_at": "2026-12-18T10:00:00Z",
                     "season": "2026-2027", "date": "2026-12-20", "time": "15:00", "home": f"H{i}", "away": f"A{i}",
                     "p_no_draw": "0.8", "rank": str(i + 1), "picked": "1" if picked else "0", "p_week": "0.41",
                     "cutoff": "0.40", "verdict": verdict, "short": "0"})
    return rows


def _results(draw_on=None):
    return [{"season": "2026-2027", "home": f"H{i}", "away": f"A{i}", "hg": 1 if i == draw_on else 2,
             "ag": 1 if i == draw_on else 0} for i in range(10)]


ODDS = {("1xbet", "2026-2027", f"H{i}", f"A{i}"): {"fetched_at": "2026-12-18T09:00:00Z", "odds_12": "1.3"}
        for i in range(4)}


def test_check_log_flags_problems():
    assert check_log(_log()) == []
    bad = _log()
    bad[0]["verdict"] = "SKIP"
    assert any("verdict" in p for p in check_log(bad))
    late = _log()
    late[0]["announced_at"] = "2026-12-21T10:00:00Z"
    assert any("after kickoff" in p for p in check_log(late))


def test_won_round_with_prices():
    w = evaluate(_log(), _results(), NOW.replace(day=22), ODDS)[0]
    assert w["status"] == "won" and w["played"] is True
    assert w["odds"]["combined"] == pytest.approx(1.3 ** 4, abs=0.01)


def test_one_draw_loses_the_round():
    w = evaluate(_log(), _results(draw_on=2), NOW.replace(day=22), ODDS)[0]
    assert w["status"] == "lost" and w["picks"][2]["result"] == "loss"


def test_unplayed_pending_then_void():
    assert evaluate(_log(), [], NOW, ODDS)[0]["status"] == "pending"
    assert evaluate(_log(), [], datetime(2027, 1, 20, tzinfo=timezone.utc), ODDS)[0]["status"] == "void"


def test_skipped_round_keeps_outcome_and_is_not_played():
    weeks = evaluate(_log("SKIP"), _results(draw_on=0), NOW.replace(day=22), ODDS)
    w = weeks[0]
    assert w["status"] == "skipped" and w["outcome"] == "lost" and w["played"] is False
    s = summarize(weeks)
    assert s["weeks_skipped"] == 1 and s["weeks_won"] == 0 and s["skipped_win_rate"] == 0.0


def test_missing_price_gives_no_combined_odds():
    w = evaluate(_log(), _results(), NOW.replace(day=22), {k: v for k, v in ODDS.items() if k[2] != "H1"})[0]
    assert w["odds"]["combined"] is None and "no price for 1 of 4" in w["odds"]["reason"]


def test_every_game_carries_its_price_and_age_not_only_the_picks():
    odds = {**ODDS, ("1xbet", "2026-2027", "H7", "A7"): {"fetched_at": "2026-12-17T10:00:00Z", "odds_12": "1.2"}}
    w = evaluate(_log(), _results(), NOW.replace(day=22), odds)[0]
    by_home = {g["home"]: g for g in w["games"]}
    assert len(w["games"]) == 10
    assert by_home["H7"]["picked"] is False and by_home["H7"]["odds"] == 1.2 and by_home["H7"]["age_hours"] == 24.0
    assert by_home["H8"]["odds"] is None and by_home["H8"]["age_hours"] is None      # no snapshot: no price
    assert by_home["H0"]["odds"] == 1.3 and by_home["H0"]["age_hours"] == 1.0
    assert w["picks"][0]["odds"] == by_home["H0"]["odds"]                            # picks and games agree
    assert w["odds"]["combined"] == pytest.approx(1.3 ** 4, abs=0.01)                # extra prices don't change it


def _pnl_root(tmp_path, weeks):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "picks.json").write_text(json.dumps({"weeks": []}))
    (docs / "corners.json").write_text(json.dumps({"weeks": []}))
    (docs / "picks12.json").write_text(json.dumps({"weeks": weeks}))
    return tmp_path


def _wk(status, results, odds=1.3):
    picks = [{"home": f"H{i}", "away": f"A{i}", "date": "2026-12-20", "result": r, "odds": odds}
             for i, r in enumerate(results)]
    return {"id": "2026-12-20", "model": "picks12-v1", "status": status, "picks": picks}


def test_pnl_counts_played_12_rounds_and_skips_the_rest(tmp_path):
    root = _pnl_root(tmp_path, [_wk("won", ["win"] * 4), _wk("lost", ["win", "loss", "win", "win"]),
                                _wk("skipped", ["win"] * 4)])
    legs, weeks, problems, _ = build(root, "1xbet", NOW)
    assert problems == [] and len(weeks) == 2
    won, lost = weeks
    assert won["profit"] == pytest.approx(1.3 ** 4 - 1, abs=0.001) and lost["profit"] == -1.0
    assert all(w["book"] == "1xbet" and w["market"] == "twelve" for w in weeks)


def test_pnl_without_12_file_still_works(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "picks.json").write_text(json.dumps({"weeks": []}))
    (docs / "corners.json").write_text(json.dumps({"weeks": []}))
    assert build(tmp_path, "1xbet", NOW)[1] == []