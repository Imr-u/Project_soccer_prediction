import csv
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "pipeline"))
import fetch_odds as fo
import odds_lookup as ol

NOW = datetime(2027, 1, 1, 18, tzinfo=timezone.utc)
ENV = {"THE_ODDS_API_KEY": "a", "THE_ODDS_API_KEY_2": "b"}


def setup(root, u45=""):
    (root / "data").mkdir()
    (root / "data" / "fixtures_all.csv").write_text(
        "Div,Date,Time,HomeTeam,AwayTeam,event_id,odds_u45,odds_o45\n"
        f"F1,02/01/2027,15:00,Brest,Marseille,e1,{u45},\n", encoding="utf-8")


def api(calls, remaining="400"):
    def get(path, key, **params):
        calls.append(params["markets"])
        markets = [
            {"key": "double_chance", "outcomes": [{"name": "Brest or Draw", "price": 1.6},
                                                  {"name": "Brest or Marseille", "price": 1.3}]},
            {"key": "alternate_totals", "outcomes": [{"name": "Under", "point": 4.5, "price": 1.2}]},
            {"key": "alternate_totals_corners", "outcomes": [{"name": "Under", "point": 11.5, "price": 1.3},
                                                             {"name": "Under", "point": 10.5, "price": 1.5}]}]
        asked = [m for m in markets if m["key"] in params["markets"].split(",")]
        return {"bookmakers": [{"key": "unibet", "markets": asked}]}, {"x-requests-remaining": remaining}
    return get


def table(root):
    with open(root / "alpha_source" / "odds" / "unibet" / "2026-2027.csv", encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def test_prices_stored_once_and_read_by_lookup(tmp_path):
    setup(tmp_path)
    calls = []
    assert fo.run(NOW, tmp_path, get=api(calls), env=ENV) == 0
    fo.run(NOW + timedelta(hours=5), tmp_path, get=api(calls), env=ENV)
    assert calls == ["double_chance,alternate_totals,alternate_totals_corners"]
    r = table(tmp_path)[0]
    assert (r["odds_12"], r["odds_u45"], r["odds_u105"]) == ("1.3", "1.2", "1.5")
    odds = ol.load_odds(tmp_path / "alpha_source" / "odds")
    new = "2027-01-01T18:00:00Z"
    args = ("2026-2027", "Brest", "Marseille", new)
    assert ol.leg_price(odds, "corners", *args, 10.5) == (1.5, None)
    assert ol.leg_price(odds, "twelve", *args) == (1.3, None)
    assert ol.leg_price(odds, "corners", *args, 11.0) == (None, "no_snapshot")      # v2 stays on Pinnacle


def test_prepaid_under45_is_not_bought_again(tmp_path):
    setup(tmp_path, u45="1.11")
    calls = []
    fo.run(NOW, tmp_path, get=api(calls), env=ENV)
    assert calls == ["double_chance,alternate_totals_corners"]
    assert table(tmp_path)[0]["odds_u45"] == "1.11"


def test_cap_stops_spending(tmp_path):
    setup(tmp_path)
    calls = []
    fo.run(NOW, tmp_path, max_credits=2, get=api(calls), env=ENV)
    assert calls == []
