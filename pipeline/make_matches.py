"""Write docs/matches.json: one row per game (logged pooled rounds plus upcoming games) with all three markets.

chance is the model's (Under 4.5) or the market's (12). Corners have no chance for their own line, so chance is
null and p_over25 (market chance of 3+ goals, what the ranking uses) is given instead.
price_age is hours since the price was fetched. result is null until the game has one.

Usage:  python pipeline/make_matches.py
"""
import csv
import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path

from corner_model import UNDER_LINE, p_over25, settle
from odds_lookup import ODDS_DIR, leg_price, load_odds, price_age_hours
from pick_12 import market
from pick_model import UNDER_MAX, RatingState, kickoff_utc, parse_date, season_of
from pooled import all_corner_results, all_results

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "data" / "fixtures_all.csv"
OUT = ROOT / "docs" / "matches.json"
LOGS = {"u45": ("picks_log.csv", "goals"), "twelve": ("picks12_log.csv", "twelve"),
        "corners": ("corner_picks_log.csv", "corners")}


def read(path):
    if not Path(path).exists():
        return []
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def num(text):
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def build(now, data=ROOT / "data", odds=None, results=None, corners=None):
    odds = load_odds(ODDS_DIR) if odds is None else odds
    results = all_results() if results is None else results
    corners = all_corner_results() if corners is None else corners
    scores = {(m["season"], m["home"], m["away"]): (m["hg"], m["ag"]) for m in results}
    counts = {(m["season"], m["home"], m["away"]): m["corners"] for m in corners}
    states = {}
    for m in results:
        states.setdefault(m.get("league", "E0"), RatingState()).add(m)

    games = {}                                   # key -> {"league", "kickoff", "date", "fixture", "logs"}
    for r in read(data / "fixtures_all.csv"):
        d = parse_date(r["Date"])
        kickoff = kickoff_utc(d, r["Time"])
        if kickoff > now:
            games[(season_of(d), r["HomeTeam"], r["AwayTeam"])] = {
                "league": r["Div"], "kickoff": kickoff, "date": d, "fixture": r, "logs": {}}
    for name, (file, _) in LOGS.items():
        for r in read(data / file):
            if not r.get("league"):              # rounds announced before pooling are not in this table
                continue
            d = date.fromisoformat(r["date"])
            g = games.setdefault((r["season"], r["home"], r["away"]), {
                "league": r["league"], "kickoff": kickoff_utc(d, r["time"]), "date": d, "fixture": None, "logs": {}})
            g["logs"][name] = r

    rows = []
    for key, g in games.items():
        season, home, away = key
        row = {"league": g["league"], "kickoff": g["kickoff"].strftime("%Y-%m-%dT%H:%M:%SZ"), "home": home, "away": away}
        fx = g["fixture"] or {}
        for name, (_, bet) in LOGS.items():
            log = g["logs"].get(name)
            announced = log["announced_at"] if log else now.strftime("%Y-%m-%dT%H:%M:%SZ")
            line = UNDER_LINE if bet == "corners" else None
            price = leg_price(odds, bet, season, home, away, announced, line)[0]
            age = price_age_hours(odds, bet, season, home, away, now.strftime("%Y-%m-%dT%H:%M:%SZ")
                                  if not log else announced, line) if price is not None else None
            cell = {"chance": None, "chance_source": "model" if name == "u45" else "market", "price": price,
                    "book": "unibet" if price is not None else None, "price_age": age,
                    "pick": bool(log) and log["picked"] == "1", "result": None}
            score = scores.get(key)
            if name == "u45":
                if log:
                    cell["chance"] = num(log["p_under"])
                else:
                    state = states.setdefault(g["league"], RatingState())
                    cell["chance"] = round(_cdf(state.expected_goals(home, away, g["date"])), 4)
                if score:
                    cell["result"] = "under" if sum(score) <= UNDER_MAX else "over"
            elif name == "twelve":
                p = num(log["p_no_draw"]) if log else market(fx)[0]
                cell["chance"] = None if p is None else round(p, 4)
                if score:
                    cell["result"] = "loss" if score[0] == score[1] else "win"
            else:
                p = num(log["p_over25"]) if log else p_over25(fx)
                cell.update(p_over25=None if p is None else round(p, 4), reference=True, line=UNDER_LINE)
                if key in counts:
                    cell["result"] = settle(counts[key], UNDER_LINE)
            row[name] = cell
        rows.append(row)
    rows.sort(key=lambda r: (r["kickoff"], r["league"], r["home"]))
    return rows


def _cdf(lam):
    from pick_model import poisson_cdf
    return poisson_cdf(UNDER_MAX, lam)


def main():
    now = datetime.now(timezone.utc)
    rows = build(now)
    OUT.write_text(json.dumps({"generated": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "matches": rows}, indent=1,
                              ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"matches.json: {len(rows)} games")
    return 0


if __name__ == "__main__":
    sys.exit(main())
