"""Build docs/combos.json: one entry per upcoming game, in the shape combo_search.py reads.

Per game: kickoff, the stored 1xbet Under 4.5 and 12 prices, the stored Pinnacle corners Under 11.0 price,
p_u45 (baseline model: Poisson chance of 4 goals or fewer), the market no-draw chance from the fixture's own
football-data 1X2 odds (information only), and how old each stored price is.

p_o12 and p_corners stay null. The 12 model has not passed its backtest and corners has no calibration, so combos
with those legs show chance / EV as n/a. Fill them in here later.

Prices are the stored snapshots (fetched once, never edited). They are NOT cut off at 8 hours as in odds_lookup;
instead each game carries its price age and a stale flag after STALE_HOURS.

Run: python3 pipeline/make_combo_data.py
"""
import argparse
import csv
import json
from datetime import date, datetime, timezone
from pathlib import Path

from odds_lookup import ODDS_DIR, _ts, load_odds
from pick_12 import market
from pooled import all_results
from pick_model import UNDER_MAX, RatingState, kickoff_utc, parse_date, poisson_cdf, season_of

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "data" / "fixtures_all.csv"
OUT = ROOT / "docs" / "combos.json"
STALE_HOURS = 24
ALIASES = {"home": ("HomeTeam", "home", "Home"), "away": ("AwayTeam", "away", "Away"),
           "date": ("Date", "date"), "time": ("Time", "time", "kickoff_time")}


def _pick(row, names):
    for n in names:
        if row.get(n) not in (None, ""):
            return row[n].strip()
    return ""


def _num(value):
    try:
        p = float(value)
    except (TypeError, ValueError):
        return None
    return p if p > 1.0 else None


def _date(text):
    try:
        return parse_date(text)
    except ValueError:
        return date.fromisoformat(text.strip()[:10])


def _age_hours(row, now):
    if row is None or not row.get("fetched_at"):
        return None
    return round((now - _ts(row["fetched_at"])).total_seconds() / 3600, 1)


def build_games(fixture_rows, odds, state, now):
    """Upcoming games (kickoff after `now`), soonest first."""
    games = []
    for r in fixture_rows:
        home, away = _pick(r, ALIASES["home"]), _pick(r, ALIASES["away"])
        if not home or not away:
            continue
        day = _date(_pick(r, ALIASES["date"]))
        kickoff = kickoff_utc(day, _pick(r, ALIASES["time"]))
        if kickoff <= now:
            continue
        season = season_of(day)
        row_1x = odds.get(("1xbet", season, home, away))
        row_pin = odds.get(("pinnacle", season, home, away))
        ages = {"1xbet": _age_hours(row_1x, now), "pinnacle": _age_hours(row_pin, now)}
        corner_column, corner_line = "odds_u11", 11.0
        row_uni = odds.get(("unibet", season, home, away))
        if row_uni:                                     # one book for all three legs once Unibet has the game
            row_1x = row_pin = row_uni
            corner_column, corner_line = "odds_u105", 10.5
            ages = {"unibet": _age_hours(row_uni, now)}
        p_no_draw, _ = market(r)
        league = _pick(r, ("Div",)) or "E0"
        rating = state.setdefault(league, RatingState()) if isinstance(state, dict) else state
        games.append({
            "league": league, "home": home, "away": away, "season": season, "kickoff": kickoff.isoformat(),
            "u45": _num(row_1x.get("odds_u45")) if row_1x else None,
            "o12": _num(row_1x.get("odds_12")) if row_1x else None,
            "corners": _num(row_pin.get(corner_column)) if row_pin else None,
            "corners_line": corner_line, "book": "unibet" if row_uni else "1xbet/pinnacle",
            "p_u45": round(poisson_cdf(UNDER_MAX, rating.expected_goals(home, away, day)), 4),
            "p_o12": None, "p_corners": None,
            "p_no_draw_market": None if p_no_draw is None else round(p_no_draw, 4),
            "age_hours": ages,
            "stale": any(a is not None and a > STALE_HOURS for a in ages.values()),
        })
    games.sort(key=lambda g: g["kickoff"])
    return games


def rating_state():
    states = {}                                  # each league has its own goal average
    for m in all_results():
        states.setdefault(m["league"], RatingState()).add(m)
    return states


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--fixtures", default=str(FIXTURES))
    ap.add_argument("--out", default=str(OUT))
    args = ap.parse_args(argv)
    with open(args.fixtures, encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        header = reader.fieldnames or []
        rows = list(reader)
    for key in ("home", "away", "date"):
        if rows and not any(n in header for n in ALIASES[key]):
            raise SystemExit(f"{args.fixtures}: no {key} column; found {header}")
    now = datetime.now(timezone.utc)
    games = build_games(rows, load_odds(ODDS_DIR), rating_state(), now)
    Path(args.out).write_text(json.dumps({"generated": now.isoformat(timespec="seconds"),
                                          "stale_hours": STALE_HOURS, "games": games}, indent=1),
                              encoding="utf-8")
    priced = sum(1 for g in games if g["u45"] or g["o12"] or g["corners"])
    print(f"{len(games)} upcoming games, {priced} with a stored price, "
          f"{sum(g['stale'] for g in games)} stale -> {args.out}")


if __name__ == "__main__":
    main()