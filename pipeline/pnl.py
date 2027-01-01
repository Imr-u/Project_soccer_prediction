"""A4: profit and loss per model -> docs/pnl.json.

Settlement comes from docs/picks.json, docs/corners.json and docs/picks12.json (the same win/loss the site shows).

Prices come from two places, never mixed within a round:
  * Rounds announced from the Odds API tables onward: the price already stored on each pick in those JSON files
    ("odds"), which is the frozen snapshot taken at announcement and checked against the 8 hour window in
    odds_lookup.py. Goals: 1xbet Under 4.5. 12: 1xbet "12". Corners on the 11.0 line (corners-v2): Pinnacle
    Under 11.0, because the live source has no 1xbet corners market.
  * Older rounds: the archived OddsPapi backfill, enrichment/odds_api/backfill/1xbet/*.csv (1xbet, 11.5 corners).
A leg of a Pinnacle-priced round never falls back to the 1xbet backfill: that is a different bet.

Pinnacle-priced corners (the 11.0 line) are a proxy for what 1xbet would have paid. They are reported under
"proxy" and are NOT added into the 1xbet-priced "markets" totals.

"12" rounds (picks12.json): only rounds with verdict PLAY are played. Rounds with status "skipped" cost nothing and
are left out entirely. Inside this file a won 12 leg is called "under" and a lost one "over", so the same profit
rules apply; nothing else changes.

Rules: 1 unit per leg and 1 unit per weekly accumulator. A void (postponed) leg and a push leg (exactly on the
11.0 line, stake refunded) are both odds 1.0. A leg with no price is left out of leg ROI and listed as unpriced.
A lost accumulator is -1 whether or not its legs have prices; a won one needs every leg priced, otherwise it is
reported as unpriced and left out of profit. A week where every leg was refunded is void with profit 0.
The hit rate leaves out pushes, so it is comparable with the break-even rate (1 / price) on a line that refunds.

Closing-line value (CLV), positive = beat the close: only available for rounds in the OddsPapi backfill, which
has the last price before kickoff. Rounds priced from snapshots have none.
  clv        = price taken / same bookmaker's last pre-kickoff Under price - 1   (margin on both sides)
  clv_novig  = price taken x fair closing probability of Under - 1               (margin removed with the
               closing Over; with no line movement it is about minus the closing margin)
Exits with an error and writes nothing if a week's derived result differs from the result in
picks.json / corners.json / picks12.json.

Usage:  python pipeline/pnl.py [--now 2026-12-12T12:00:00Z]
"""
import argparse
import csv
import json
import math
import sys
from datetime import datetime, timezone
from pathlib import Path

from odds_lookup import BETS, bet_for

ROOT = Path(__file__).resolve().parent.parent
BACKFILL = Path("enrichment") / "odds_api" / "backfill"
SOURCES = {"goals": "picks.json", "corners": "corners.json", "twelve": "picks12.json"}
OPTIONAL_SOURCES = {"twelve"}                # may not exist before the first 12 round is validated
TWELVE_RESULT = {"win": "under", "loss": "over"}     # picks12.json names -> the names used below
PRIORITY = {"announce": 0, "backfill": 1}
SETTLED = ("under", "over", "push", "void")
REFERENCE = BETS["goals"]["book"]            # 1xbet: the bookmaker you bet with
PROXY_BOOK = BETS["corners"]["book"]         # pinnacle
PROXY_LINE = BETS["corners"]["line"]         # 11.0
# corner counts below 4 that were checked against a match report and are real: (home, away, date)
VERIFIED_LOW_CORNERS = {("Nott'm Forest", "Chelsea", "2026-11-27")}


def _f(text):
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def load_prices(odds_dir, book):
    """Archived backfill prices for one bookmaker from every season file in odds_dir/<book>/."""
    best = {}
    for path in sorted((Path(odds_dir) / book).glob("*.csv")):
        with open(path, encoding="utf-8", newline="") as f:
            for r in csv.DictReader(f):
                if r["bookmaker"] != book:
                    continue
                key = (r["market"], r["model"], r["batch_id"], r["home"], r["away"])
                if key not in best or PRIORITY.get(r["kind"], 9) < best[key][0]:
                    best[key] = (PRIORITY.get(r["kind"], 9), {"price": _f(r["price"]), "source": r["price_source"],
                                                              "closing": _f(r["closing_price"]),
                                                              "closing_over": _f(r.get("closing_over_price"))})
    return {k: v[1] for k, v in best.items()}


def price_book(market, week):
    """Where a round's prices come from: its odds_lookup book; old 11.5 corners rounds use the 1xbet backfill."""
    if market == "corners" and week.get("line") not in (PROXY_LINE, 10.5):
        return REFERENCE
    return bet_for(market, week.get("announced_at"), week.get("line"))["book"]


def derive_status(results):
    states = set(results)
    if "over" in states:
        return "lost"
    if "pending" in states:
        return "pending"
    if "void" in states or states == {"push"}:
        return "void"
    return "won"


def build(root, book, now):
    prices = load_prices(root / BACKFILL, book)
    legs, weeks, problems, warnings = [], [], [], []
    for market, fname in SOURCES.items():
        path = root / "docs" / fname
        if market in OPTIONAL_SOURCES and not path.exists():
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        for w in data["weeks"]:
            if w["status"] in ("skipped", "replaced"):
                continue
            wbook = price_book(market, w)
            wl = []
            for p in w["picks"]:
                result = TWELVE_RESULT.get(p["result"], p["result"]) if market == "twelve" else p["result"]
                px = prices.get((market, w["model"], w["id"], p["home"], p["away"]), {}) if wbook == book else {}
                snapshot = p.get("odds")
                if result in ("void", "push"):
                    price, source = 1.0, ""
                elif snapshot is not None:
                    price, source = snapshot, "snapshot"
                else:
                    price, source = px.get("price"), px.get("source", "")
                profit = None
                if price is not None:
                    profit = {"under": price - 1, "over": -1.0, "push": 0.0, "void": 0.0}.get(result)
                closing = px.get("closing")
                closing_over = px.get("closing_over")
                played = result in ("under", "over")
                clv = (price / closing - 1) if (played and price and closing) else None
                novig = None
                if played and price and closing and closing_over:
                    fair_under = (1 / closing) / (1 / closing + 1 / closing_over)
                    novig = price * fair_under - 1
                if (market == "corners" and p.get("corners") is not None and p["corners"] < 4
                        and (p["home"], p["away"], p["date"]) not in VERIFIED_LOW_CORNERS):
                    warnings.append(f"suspect corner count {p['corners']}: {p['home']} v {p['away']} ({p['date']})")
                wl.append({"market": market, "model": w["model"], "week": w["id"], "book": wbook,
                           "home": p["home"], "away": p["away"], "result": result, "price": price,
                           "price_source": source, "profit": profit, "clv": clv, "clv_novig": novig})
            derived = derive_status([l["result"] for l in wl])
            if derived != w["status"]:
                problems.append(f"{market} {w['id']}: derived {derived} but {fname} says {w['status']}")
            odds = None
            if derived in ("won", "void", "lost") and all(l["price"] is not None for l in wl):
                odds = math.prod(l["price"] for l in wl)      # combined odds if every leg is priced
            profit = -1.0 if derived == "lost" else (odds - 1 if odds and derived in ("won", "void") else None)
            week = {"market": market, "model": w["model"], "id": w["id"], "book": wbook, "status": derived,
                    "acc_odds": round(odds, 3) if odds else None,
                    "profit": None if profit is None else round(profit, 3),
                    "unpriced": derived in ("won", "void") and odds is None}
            if "line" in w:
                week["line"] = w["line"]
            weeks.append(week)
            legs += wl
    return legs, weeks, problems, warnings


def summarize(legs, weeks):
    settled = [l for l in legs if l["result"] in SETTLED]
    priced = [l for l in settled if l["price"] is not None]
    played = [l for l in priced if l["result"] in ("under", "over")]     # pushes and voids are refunds, not results
    wins = sum(1 for l in played if l["result"] == "under")
    clv = [l["clv"] for l in legs if l["clv"] is not None]
    nv = [l["clv_novig"] for l in legs if l["clv_novig"] is not None]
    leg_profit = sum(l["profit"] for l in priced)
    fin = [w for w in weeks if w["status"] in ("won", "lost", "void")]
    counted = [w for w in fin if w["profit"] is not None]
    with_odds = [w for w in fin if w["acc_odds"] and w["status"] in ("won", "lost")]
    acc_profit = sum(w["profit"] for w in counted)
    r = lambda x, n=3: None if x is None else round(x, n)
    return {
        "legs": {"settled": len(settled), "priced": len(priced), "unpriced": len(settled) - len(priced),
                 "priced_from_snapshot": sum(1 for l in priced if l["price_source"] == "snapshot"),
                 "pushed": sum(1 for l in settled if l["result"] == "push"),
                 "wins": wins, "hit_rate": r(wins / len(played)) if played else None,
                 "break_even_rate": r(sum(1 / l["price"] for l in played) / len(played)) if played else None,
                 "profit": r(leg_profit), "roi": r(leg_profit / len(priced)) if priced else None,
                 "clv_mean": r(sum(clv) / len(clv), 4) if clv else None, "clv_n": len(clv),
                 "clv_novig_mean": r(sum(nv) / len(nv), 4) if nv else None, "clv_novig_n": len(nv)},
        "accumulators": {"finished": len(fin), "counted": len(counted),
                         "unpriced": sum(1 for w in fin if w["unpriced"]),
                         "won": sum(1 for w in fin if w["status"] == "won"),
                         "lost": sum(1 for w in fin if w["status"] == "lost"),
                         "profit": r(acc_profit), "roi": r(acc_profit / len(counted)) if counted else None,
                         "priced_weeks": len(with_odds),
                         "win_rate_priced": r(sum(1 for w in with_odds if w["status"] == "won") / len(with_odds)) if with_odds else None,
                         "break_even_rate": r(sum(1 / w["acc_odds"] for w in with_odds) / len(with_odds)) if with_odds else None,
                         "avg_odds": r(sum(w["acc_odds"] for w in with_odds) / len(with_odds), 2) if with_odds else None}}


def build_output(legs, weeks, warnings, now):
    """The docs/pnl.json content. Pinnacle-priced weeks go under "proxy", never into the 1xbet "markets" totals."""
    is_ref = lambda x: x["book"] != PROXY_BOOK
    markets = {"goals": summarize([l for l in legs if l["market"] == "goals"],
                                  [w for w in weeks if w["market"] == "goals"]),
               "corners": summarize([l for l in legs if l["market"] == "corners" and is_ref(l)],
                                    [w for w in weeks if w["market"] == "corners" and is_ref(w)]),
               "twelve": summarize([l for l in legs if l["market"] == "twelve"],
                                   [w for w in weeks if w["market"] == "twelve"])}
    proxy_weeks = [w for w in weeks if not is_ref(w)]
    proxy = {}
    if proxy_weeks:
        proxy["corners"] = {"book": PROXY_BOOK,
                            "note": (f"Priced at {PROXY_BOOK.capitalize()}'s Under {PROXY_LINE:g} odds, not {REFERENCE}'s "
                                     f"(no {REFERENCE} corners market in the live source), so profit is an estimate."),
                            **summarize([l for l in legs if not is_ref(l)], proxy_weeks)}
    models = {}
    for m in sorted({l["model"] for l in legs}):
        ml, mw = [l for l in legs if l["model"] == m], [w for w in weeks if w["model"] == m]
        models[m] = {"price_book": ml[0]["book"], **summarize(ml, mw)}
    return {"generated": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "bookmaker": REFERENCE,
            "stake": "1 unit per leg and per weekly accumulator; void or pushed leg = odds 1.0",
            "clv_note": ("clv = price taken / same bookmaker's last pre-kickoff price - 1 (margin on both sides); "
                         "clv_novig = price taken x fair closing probability - 1 (margin removed with the closing Over); "
                         "only for rounds in the OddsPapi backfill"),
            "markets": markets, "proxy": proxy, "models": models, "weeks": weeks, "warnings": warnings}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--now")
    args = ap.parse_args()
    root = Path(args.root)
    now = datetime.fromisoformat(args.now.replace("Z", "+00:00")) if args.now else datetime.now(timezone.utc)

    legs, weeks, problems, warnings = build(root, REFERENCE, now)
    if problems:
        for p in problems:
            print(f"ERROR: {p}", file=sys.stderr)
        return 1

    out = build_output(legs, weeks, warnings, now)
    dest = root / "docs" / "pnl.json"
    dest.write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    rows = {**out["markets"], **{f"{k}-{v['book']}": v for k, v in out["proxy"].items()}, **out["models"]}
    for name, s in rows.items():
        L, A = s["legs"], s["accumulators"]
        print(f"{name}: legs {L['wins']}/{L['priced']} won (needed {L['break_even_rate']}), pushed {L['pushed']}, "
              f"ROI {L['roi']}, unpriced {L['unpriced']}, from snapshots {L['priced_from_snapshot']}, "
              f"CLV {L['clv_mean']} (no-vig {L['clv_novig_mean']}, n={L['clv_novig_n']}) "
              f"| accumulators {A['won']}W {A['lost']}L, profit {A['profit']}, unpriced {A['unpriced']}")
    for w in warnings:
        print(f"WARNING: {w}")
    return 0


if __name__ == "__main__":
    sys.exit(main())