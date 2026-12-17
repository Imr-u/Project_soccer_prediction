import sys
from datetime import datetime, timezone
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "pipeline"))
import odds_lookup as ol
import validate_corner_picks as vc
import validate_picks as vp

ANNOUNCED = "2026-12-12T10:00:00Z"
NOW = datetime(2026, 12, 14, tzinfo=timezone.utc)
HEADER = "season,event_id,kickoff,home,away,fetched_at,odds_12,odds_u45,odds_o45,odds_u11,odds_o11,corners_line"


def snap(fetched="2026-12-12T09:55:00Z", **cols):
    return {"fetched_at": fetched, **{k: str(v) for k, v in cols.items()}}


def entry(book, home, **kw):
    return {(book, "2026-2027", home, "X"): snap(**kw)}


def test_price_inside_the_window():
    odds = entry("1xbet", "A", odds_u45=1.2)
    assert ol.leg_price(odds, "goals", "2026-2027", "A", "X", ANNOUNCED) == (1.2, None)


def test_window_is_eight_hours_either_side():
    ok_before = entry("1xbet", "A", fetched="2026-12-12T02:30:00Z", odds_u45=1.2)     # 7.5h before
    late = entry("1xbet", "B", fetched="2026-12-12T19:00:00Z", odds_u45=1.2)          # 9h after
    early = entry("1xbet", "C", fetched="2026-12-12T00:30:00Z", odds_u45=1.2)         # 9.5h before
    assert ol.leg_price(ok_before, "goals", "2026-2027", "A", "X", ANNOUNCED)[0] == 1.2
    assert ol.leg_price(late, "goals", "2026-2027", "B", "X", ANNOUNCED) == (None, "outside_window")
    assert ol.leg_price(early, "goals", "2026-2027", "C", "X", ANNOUNCED) == (None, "outside_window")


def test_not_offered_and_no_snapshot():
    blank = entry("1xbet", "A", odds_u45="")
    assert ol.leg_price(blank, "goals", "2026-2027", "A", "X", ANNOUNCED) == (None, "not_offered")
    assert ol.leg_price({}, "goals", "2026-2027", "A", "X", ANNOUNCED) == (None, "no_snapshot")


def test_corners_use_pinnacle_under_11():
    odds = {**entry("1xbet", "A", odds_u11=9.9), **entry("pinnacle", "A", odds_u11=1.7)}
    assert ol.leg_price(odds, "corners", "2026-2027", "A", "X", ANNOUNCED) == (1.7, None)


def test_load_odds_reads_tables_skips_other_formats_and_keeps_earliest(tmp_path):
    folder = tmp_path / "1xbet"
    folder.mkdir()
    (folder / "2026-2027.csv").write_text(
        HEADER + "\n"
        "2026-2027,e1,2026-12-13T14:00:00Z,A,X,2026-12-12T09:55:00Z,1.1,1.2,4.1,,,\n"
        "2026-2027,e1,2026-12-13T14:00:00Z,A,X,2026-12-12T11:00:00Z,1.1,1.4,4.1,,,\n")
    (folder / "old.csv").write_text("kind,market\nbackfill,goals\n")
    odds = ol.load_odds(tmp_path)
    assert list(odds) == [("1xbet", "2026-2027", "A", "X")]
    assert odds[("1xbet", "2026-2027", "A", "X")]["odds_u45"] == "1.2"


def test_round_odds_combined_and_reasons():
    block = ol.round_odds("goals", [1.2, 1.5], True)
    assert block == {"label": "Under 4.5", "book": "1xbet", "combined": 1.8, "reason": None}
    partial = ol.round_odds("goals", [1.2, None], True)
    assert partial["combined"] is None and partial["reason"] == "no price for 1 of 2 picks"
    assert ol.round_odds("goals", [1.2, 1.5], False) is None            # no snapshots at all: nothing shown


def goals_row(home, rank):
    return {"batch_id": "b1", "model": "baseline-v2", "announced_at": ANNOUNCED, "season": "2026-2027",
            "date": "2026-12-13", "time": "14:00", "home": home, "away": "X", "exp_goals": "2.5", "p_under": "0.88",
            "rank": str(rank) if rank else "", "picked": "1" if rank else "0"}


def goals_results():
    return [{"season": "2026-2027", "home": h, "away": "X", "hg": 1, "ag": 0} for h in "ABC"]


def test_goals_round_gets_prices_and_combined_odds():
    rows = [goals_row("A", 1), goals_row("B", 2), goals_row("C", 0)]
    odds = {**entry("1xbet", "A", odds_u45=1.2), **entry("1xbet", "B", odds_u45=1.5), **entry("1xbet", "C", odds_u45=1.3)}
    week = vp.evaluate(rows, goals_results(), NOW, odds)[0]
    assert [p["odds"] for p in week["picks"]] == [1.2, 1.5]
    assert week["odds"]["combined"] == 1.8 and week["odds"]["label"] == "Under 4.5" and week["odds"]["book"] == "1xbet"
    assert {g["home"]: g["odds"] for g in week["games"]} == {"A": 1.2, "B": 1.5, "C": 1.3}


def test_goals_round_without_snapshots_shows_no_odds():
    rows = [goals_row("A", 1), goals_row("B", 2), goals_row("C", 0)]
    week = vp.evaluate(rows, goals_results(), NOW)[0]
    assert week["odds"] is None
    assert all(p["odds"] is None for p in week["picks"]) and all(g["odds"] is None for g in week["games"])


def corner_row(model, home, rank):
    return {"batch_id": "b1", "model": model, "announced_at": ANNOUNCED, "season": "2026-2027",
            "date": "2026-12-13", "time": "14:00", "home": home, "away": "X", "p_over25": "0.5",
            "rank": str(rank), "picked": "1"}


def corner_results():
    return [{"season": "2026-2027", "home": h, "away": "X", "corners": 8} for h in "ABC"]


def test_corners_v2_round_is_priced_from_pinnacle():
    rows = [corner_row("corners-v2", h, i + 1) for i, h in enumerate("ABC")]
    odds = {**entry("pinnacle", "A", odds_u11=1.7), **entry("pinnacle", "B", odds_u11=1.9), **entry("pinnacle", "C", odds_u11=1.6)}
    week = vc.evaluate(rows, corner_results(), NOW, odds)[0]
    assert [p["odds"] for p in week["picks"]] == [1.7, 1.9, 1.6]
    assert week["odds"]["combined"] == 5.17 and week["odds"]["label"] == "Under 11.0" and week["odds"]["book"] == "pinnacle"


def test_corners_v1_round_never_gets_odds():
    rows = [corner_row("corners-v1", h, i + 1) for i, h in enumerate("ABC")]
    odds = {**entry("pinnacle", "A", odds_u11=1.7), **entry("pinnacle", "B", odds_u11=1.9), **entry("pinnacle", "C", odds_u11=1.6)}
    week = vc.evaluate(rows, corner_results(), NOW, odds)[0]
    assert week["odds"] is None and all(p["odds"] is None for p in week["picks"])


# ---- price_warnings (fix f) ----

NEW = "2026-12-19T10:00:00Z"        # announced after odds went live
OLD = "2026-12-11T22:58:19Z"        # announced before odds went live
FULL = {"label": "Under 4.5", "book": "1xbet", "combined": 1.8, "reason": None}
PARTIAL = {"label": "Under 4.5", "book": "1xbet", "combined": None, "reason": "no price for 2 of 5 picks"}


def _week(announced, odds, model="baseline-v2", line=None):
    w = {"id": "2026-12-19", "model": model, "announced_at": announced, "odds": odds}
    if line is not None:
        w["line"] = line
    return w


def test_warnings_silent_for_rounds_before_odds_went_live():
    assert ol.price_warnings([_week(OLD, None)], "goals") == []


def test_warnings_silent_for_a_fully_priced_round():
    assert ol.price_warnings([_week(NEW, FULL)], "goals") == []


def test_warning_when_a_new_round_has_no_snapshot():
    msgs = ol.price_warnings([_week(NEW, None)], "goals")
    assert len(msgs) == 1 and "no stored price for any game" in msgs[0] and "2026-12-19" in msgs[0]


def test_warning_when_some_picks_have_no_price():
    msgs = ol.price_warnings([_week(NEW, PARTIAL)], "goals")
    assert len(msgs) == 1 and "no price for 2 of 5 picks" in msgs[0]


def test_warning_starts_on_the_go_live_day():
    assert len(ol.price_warnings([_week("2026-12-14T00:00:00Z", None)], "goals")) == 1


def test_warnings_for_corners_skip_v1_and_cover_v2():
    v1 = _week(NEW, None, model="corners-v1", line=11.5)
    v2 = _week(NEW, None, model="corners-v2", line=11.0)
    assert ol.price_warnings([v1], "corners") == []
    assert len(ol.price_warnings([v2], "corners")) == 1