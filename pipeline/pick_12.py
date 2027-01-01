"""The "12" picker with a play/skip rule: take the LEGS games with the highest chance of NO draw each round,
and play the round only when its win chance is at or above the median of all PREVIOUS rounds.

Chance of no draw = 1 - draw share of the bookmaker's 1X2 odds with the margin removed (AvgH/D/A, else B365H/D/A).
This is the market's view, not a model, and it claims no edge. The skip rule raises the win rate, but the
tickets it keeps pay less, so profit is not claimed either.

Play rule (no look-ahead): round t is played when p_week(t) >= median(p_week of rounds 1..t-1), and only after
WARMUP_WEEKS rounds of history exist. p_week = product of the LEGS picks' no-draw chances.

Two modes:
  backtest (default)  rules on alpha_source/*.csv: weeks are 10 games in date order within a season, only
                      finished seasons (38 full weeks). Price proxy 1 / (1/H + 1/A) from the same 1X2 odds,
                      margin included (real 12 prices are not in these files).
  --live              reads data/fixtures.csv, picks the LEGS upcoming games, prices them with the stored 1xbet
                      odds_12 (never a fallback value), and says PLAY or SKIP against the median of past rounds.

Run: python3 pipeline/pick_12.py [--from-season 2022-2023]     (--from-season "" = every finished season)
     python3 pipeline/pick_12.py --live
"""
import argparse
import bisect
import csv
import math
import statistics
from datetime import datetime, timezone
from pathlib import Path

from odds_lookup import ODDS_DIR, load_odds
from pick_model import kickoff_utc, parse_date, season_of
from update_results import ALPHA_SOURCE

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "data" / "fixtures.csv"
LEGS = 4
MIN_PRICE = 1.20           # a 12 leg priced below this (or with no price) is never picked
WEEK_SIZE = 10
FULL_SEASON_WEEKS = 38
WARMUP_WEEKS = 20          # rounds of history needed before the median cutoff exists
ODDS_SETS = (("AvgH", "AvgD", "AvgA"), ("B365H", "B365D", "B365A"))
ALIASES = {"home": ("HomeTeam", "home", "Home"), "away": ("AwayTeam", "away", "Away"),
           "date": ("Date", "date"), "time": ("Time", "time", "kickoff_time")}


def market(row):
    """(p_no_draw, price_12) from 1X2 odds, or (None, None). Margin removed for the chance, kept for the price."""
    for h, d, a in ODDS_SETS:
        try:
            oh, od, oa = (float(row[c]) for c in (h, d, a))
        except (KeyError, TypeError, ValueError):
            continue
        if min(oh, od, oa) <= 1.0:
            continue
        inv_h, inv_d, inv_a = 1 / oh, 1 / od, 1 / oa
        return 1 - inv_d / (inv_h + inv_d + inv_a), 1 / (inv_h + inv_a)
    return None, None


# ---------- backtest ----------

def load_matches(alpha_source=ALPHA_SOURCE):
    rows = []
    for path in sorted(Path(alpha_source).glob("*.csv")):
        with open(path, encoding="utf-8-sig", errors="replace", newline="") as f:
            for r in csv.DictReader(f):
                home = (r.get("HomeTeam") or "").strip()
                try:
                    hg, ag = int(float(r["FTHG"])), int(float(r["FTAG"]))
                except (KeyError, TypeError, ValueError):
                    continue
                if not home:
                    continue
                p, price = market(r)
                rows.append({"season": path.stem, "date": parse_date(r["Date"]), "home": home,
                             "away": r["AwayTeam"].strip(), "hg": hg, "ag": ag, "p": p, "price": price})
    rows.sort(key=lambda m: (m["date"], m["home"]))
    return rows


def make_weeks(matches, finished_only=True):
    """Full 10-game weeks. finished_only keeps seasons with 38 full weeks; False also keeps the current season's
    completed weeks (used for the live cutoff history)."""
    by_season = {}
    for m in matches:
        by_season.setdefault(m["season"], []).append(m)
    weeks = []
    for season in sorted(by_season):
        chunks = [by_season[season][i:i + WEEK_SIZE] for i in range(0, len(by_season[season]), WEEK_SIZE)]
        if finished_only and sum(len(c) == WEEK_SIZE for c in chunks) < FULL_SEASON_WEEKS:
            continue
        weeks += [{"season": season, "week": i, "games": c}
                  for i, c in enumerate(chunks, 1) if len(c) == WEEK_SIZE]
    return weeks


def add_cutoffs(rows):
    """Add 'cutoff' (median of earlier rounds' p_week, None during warmup) and 'play'. Rows must be in date order.
    Round t only sees rounds before it, so there is no look-ahead."""
    history = []                                   # sorted p_week of earlier rounds
    for r in rows:
        r["cutoff"] = statistics.median(history) if len(history) >= WARMUP_WEEKS else None
        r["play"] = r["cutoff"] is not None and r["p_week"] >= r["cutoff"]
        bisect.insort(history, r["p_week"])
    return rows


def evaluate(weeks):
    """One result per week whose games all have market odds, with the play/skip decision attached."""
    out = []
    for w in weeks:
        g = w["games"]
        if any(x["p"] is None for x in g):
            continue
        picks = sorted(g, key=lambda x: -x["p"])[:LEGS]
        n_ok = sum(1 for x in g if x["hg"] != x["ag"])
        out.append({"season": w["season"], "week": w["week"],
                    "p_week": math.prod(x["p"] for x in picks),
                    "won": all(x["hg"] != x["ag"] for x in picks),
                    "price": math.prod(x["price"] for x in picks),
                    "random_p": math.comb(n_ok, LEGS) / math.comb(len(g), LEGS)})
    return add_cutoffs(out)


def summary(rows):
    n = len(rows)
    if not n:
        return None
    won = [r for r in rows if r["won"]]
    avg_price = sum(r["price"] for r in rows) / n
    return {"weeks": n, "win_rate": len(won) / n, "avg_price": avg_price,
            "profit_per_stake": sum(r["price"] for r in won) / n - 1, "break_even": 1 / avg_price}


def _line(label, s):
    if s is None:
        return f"{label:<16}no weeks"
    return (f"{label:<16}{s['weeks']:>6}{s['win_rate']:>10.1%}{s['avg_price']:>11.2f}"
            f"{s['break_even']:>11.1%}{s['profit_per_stake']:>+14.1%}")


def report(rows, from_season):
    rows = [r for r in rows if r["season"] >= from_season]
    rated = [r for r in rows if r["cutoff"] is not None]      # weeks where a decision was possible
    played = [r for r in rated if r["play"]]
    if not rated:
        print("No weeks to evaluate (not enough history for the cutoff).")
        return
    rand = sum(r["random_p"] for r in rated) / len(rated)
    print(f"Weeks with a decision: {len(rated)} (from {from_season or 'first season'}, warmup {WARMUP_WEEKS}), "
          f"{LEGS} legs, price proxy from 1X2 odds")
    print(f"Share played: {len(played) / len(rated):.0%} | random win rate on these weeks: {rand:.1%}\n")
    print(f"{'':<16}{'weeks':>6}{'win rate':>10}{'avg price':>11}{'break-even':>11}{'profit/stake':>14}")
    print(_line("play every week", summary(rated)))
    print(_line("median rule", summary(played)))
    print("\nBy season (median rule): played / decided, win rate, profit per stake")
    for season in sorted({r["season"] for r in rated}):
        dec = [r for r in rated if r["season"] == season]
        s = summary([r for r in dec if r["play"]])
        tail = f"{s['win_rate']:.1%}  {s['profit_per_stake']:+.1%}" if s else "no weeks played"
        print(f"  {season}  {sum(r['play'] for r in dec):>3} / {len(dec):<3}  {tail}")


# ---------- live ----------

def _pick(row, names):
    for n in names:
        if row.get(n) not in (None, ""):
            return row[n].strip()
    return ""


def pick_live(fixture_rows, odds, now):
    """The LEGS upcoming games with the highest market no-draw chance, with stored 1xbet 12 prices.

    Returns {"picks": [...], "total": product of prices or None, "p_week": product of chances or None,
             "unranked": games without 1X2 odds}.
    """
    cands, unranked = [], 0
    for r in fixture_rows:
        home, away = _pick(r, ALIASES["home"]), _pick(r, ALIASES["away"])
        if not home or not away:
            continue
        try:
            day = parse_date(_pick(r, ALIASES["date"]))
        except ValueError:
            day = datetime.fromisoformat(_pick(r, ALIASES["date"])[:10]).date()
        kickoff = kickoff_utc(day, _pick(r, ALIASES["time"]))
        if kickoff <= now:
            continue
        p, _ = market(r)
        if p is None:
            unranked += 1
            continue
        row = odds.get(("1xbet", season_of(day), home, away))
        try:
            price = float(row["odds_12"]) if row else None
        except (KeyError, TypeError, ValueError):
            price = None
        cands.append({"home": home, "away": away, "kickoff": kickoff.isoformat(), "p_no_draw": p,
                      "price": price if price and price > 1.0 else None})
    picks = sorted(cands, key=lambda c: -c["p_no_draw"])[:LEGS]
    prices = [c["price"] for c in picks]
    full = len(picks) == LEGS
    return {"picks": picks, "unranked": unranked,
            "total": round(math.prod(prices), 2) if full and None not in prices else None,
            "p_week": math.prod(c["p_no_draw"] for c in picks) if full else None}


def history_cutoff(rows):
    """Median p_week of all completed rounds, or None before WARMUP_WEEKS rounds exist."""
    ps = [r["p_week"] for r in rows]
    return statistics.median(ps) if len(ps) >= WARMUP_WEEKS else None


def report_live(res, cutoff):
    if len(res["picks"]) < LEGS:
        print(f"Only {len(res['picks'])} upcoming games have 1X2 odds; need {LEGS}. Unranked: {res['unranked']}")
    for c in res["picks"]:
        price = f"{c['price']:.2f}" if c["price"] else "no stored price"
        print(f"{c['home']} v {c['away']}  no-draw {100 * c['p_no_draw']:.1f}%  12 @ {price}")
    if res["total"] is not None:
        print(f"Total {res['total']:.2f} (market ranking, no edge claimed)")
    elif res["picks"]:
        print("Total: n/a (a pick has no stored 1xbet 12 price)")
    if res["p_week"] is not None:
        if cutoff is None:
            print(f"Week win chance {res['p_week']:.1%}; no decision yet (fewer than {WARMUP_WEEKS} past rounds)")
        else:
            verdict = "PLAY" if res["p_week"] >= cutoff else "SKIP"
            print(f"Week win chance {res['p_week']:.1%} vs median of past rounds {cutoff:.1%} -> {verdict}")
    if res["unranked"]:
        print(f"{res['unranked']} upcoming games skipped: no 1X2 odds in fixtures.csv")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--from-season", default="2022-2023")
    ap.add_argument("--alpha-source", default=str(ALPHA_SOURCE))
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--fixtures", default=str(FIXTURES))
    args = ap.parse_args(argv)
    matches = load_matches(args.alpha_source)
    if args.live:
        with open(args.fixtures, encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        cutoff = history_cutoff(evaluate(make_weeks(matches, finished_only=False)))
        report_live(pick_live(rows, load_odds(ODDS_DIR), datetime.now(timezone.utc)), cutoff)
        return
    weeks = make_weeks(matches)
    print(f"Finished seasons: {sorted({w['season'] for w in weeks})}")
    report(evaluate(weeks), args.from_season)


if __name__ == "__main__":
    main()