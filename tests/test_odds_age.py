import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "pipeline"))
from odds_lookup import leg_price, price_age_hours, stale_warnings  # noqa: E402

KEY = ("1xbet", "2026-2027", "A", "B")


def test_old_price_still_counts_and_has_an_age():
    odds = {KEY: {"fetched_at": "2026-12-15T10:00:00Z", "odds_12": "1.3"}}
    assert leg_price(odds, "twelve", "2026-2027", "A", "B", "2026-12-19T10:00:00Z") == (1.3, None)
    assert price_age_hours(odds, "twelve", "2026-2027", "A", "B", "2026-12-19T10:00:00Z") == 96.0


def test_reasons_are_unchanged():
    assert leg_price({}, "twelve", "2026-2027", "A", "B", "2026-12-19T10:00:00Z") == (None, "no_snapshot")
    odds = {KEY: {"fetched_at": "2026-12-15T10:00:00Z", "odds_12": ""}}
    assert leg_price(odds, "twelve", "2026-2027", "A", "B", "2026-12-19T10:00:00Z") == (None, "not_offered")
    assert price_age_hours({}, "twelve", "2026-2027", "A", "B", "2026-12-19T10:00:00Z") is None


def test_stale_warnings_only_for_priced_legs_over_24h():
    week = {"id": "r1", "announced_at": "2026-12-19T10:00:00Z",
            "picks": [{"home": "A", "away": "B", "odds": 1.3, "age_hours": 30.0},
                      {"home": "C", "away": "D", "odds": 1.3, "age_hours": 5.0},
                      {"home": "E", "away": "F", "odds": None, "age_hours": None}]}
    msgs = stale_warnings([week], "twelve")
    assert len(msgs) == 1 and "A v B" in msgs[0]
    week["announced_at"] = "2026-12-10T10:00:00Z"            # before odds went live: silent
    assert stale_warnings([week], "twelve") == []