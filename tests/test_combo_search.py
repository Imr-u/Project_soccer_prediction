import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "pipeline"))
from combo_search import format_combo, search  # noqa: E402


def g(home, u45=None, o12=None, corners=None, p=None, p12=None, pc=None):
    return {"home": home, "away": "X", "u45": u45, "o12": o12, "corners": corners,
            "p_u45": p, "p_o12": p12, "p_corners": pc}


def test_no_games_or_no_prices():
    assert search([], 3.0) == []
    assert search([g("A")], 3.0) == []


def test_one_leg_per_game_and_within_tolerance():
    games = [g("A", 1.5, 1.6), g("B", 1.4, 1.7), g("C", 1.3)]
    res = search(games, 2.2, top=50)
    assert res
    for c in res:
        homes = [leg["home"] for leg in c["legs"]]
        assert len(homes) == len(set(homes))
        assert 2.2 * 0.9 <= c["total"] <= 2.2 * 1.1


def test_missing_and_invalid_prices_are_skipped():
    games = [g("A", None, 2.0), g("B", 0.9, None)]
    res = search(games, 2.0)
    assert len(res) == 1 and res[0]["legs"][0]["leg"] == "o12"


def test_corner_free_wins_a_tie():
    games = [g("A", u45=2.0), g("B", corners=2.0), g("C", u45=2.0)]
    best = search(games, 4.0, top=1)[0]
    assert not best["estimate"]
    assert {leg["home"] for leg in best["legs"]} == {"A", "C"}


def test_refund_total_and_estimate_flag():
    c = search([g("A", u45=2.0), g("B", corners=3.0)], 6.0)[0]
    assert c["total"] == pytest.approx(6.0)
    assert c["refund_total"] == pytest.approx(2.0)
    assert c["estimate"] is True


def test_modelled_combo_shows_chance_and_ev():
    c = search([g("A", u45=2.0, p=0.5)], 2.0)[0]
    assert c["modelled"] is True
    assert c["prob"] == pytest.approx(0.5) and c["ev"] == pytest.approx(0.0)
    assert "expected value" in format_combo(1, c)


def test_unmodelled_legs_hide_chance_and_ev():
    c = search([g("A", o12=2.0)], 2.0)[0]
    assert c["modelled"] is False and c["ev"] is None
    assert c["prob"] == pytest.approx(0.5)          # placeholder, tie-break only
    text = format_combo(1, c)
    assert "n/a" in text and "expected value" not in text and "12" in text
    c = search([g("A", u45=2.0, p=None)], 2.0)[0]   # Under 4.5 without a model probability
    assert c["modelled"] is False and c["ev"] is None


def test_mixed_combo_is_unmodelled_and_names_the_gap():
    c = search([g("A", u45=2.0, p=0.6), g("B", corners=2.0)], 4.0)[0]
    assert c["modelled"] is False and c["ev"] is None
    assert c["unmodelled"] == ["corners"]
    assert "no model yet for: corners" in format_combo(1, c)


def test_p_o12_and_p_corners_make_a_combo_modelled():
    c = search([g("A", o12=2.0, p12=0.4), g("B", corners=2.0, pc=0.45)], 4.0)[0]
    assert c["modelled"] is True
    assert c["prob"] == pytest.approx(0.4 * 0.45)
    assert c["ev"] == pytest.approx(0.4 * 0.45 * 4.0 - 1)


def test_invalid_model_probability_is_ignored():
    c = search([g("A", u45=2.0, p=1.5)], 2.0)[0]
    assert c["modelled"] is False


def test_max_legs_and_no_match():
    games = [g("A", 1.2), g("B", 1.2), g("C", 1.2)]
    assert search(games, 1.2 ** 3, max_legs=2) == []
    assert len(search(games, 1.2 ** 3, max_legs=3)[0]["legs"]) == 3