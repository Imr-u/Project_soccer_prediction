"""A4: profit and loss per model -> docs/pnl.json.

Settlement comes from docs/picks.json and docs/corners.json (the same win/loss the site shows);
prices come from the archived OddsPapi backfill, enrichment/odds_api/backfill/<bookmaker>/*.csv, for ONE
bookmaker (default 1xbet). That covers the rounds already played. Rounds priced from The Odds API are added in
a later stage, so until then their legs show as unpriced.

Rules: 1 unit per leg and 1 unit per weekly accumulator. A void leg is odds 1.0. A leg with no price is
left out of leg ROI and listed as unpriced. A lost accumulator is -1 whether or not its legs have prices;
a won one needs every leg priced, otherwise it is reported as unpriced and left out of profit.

Closing-line value (CLV), positive = beat the close:
  clv        = price taken / same bookmaker's last pre-kickoff Under price - 1   (margin on both sides;
               measures line movement)
  clv_novig  = price taken x fair closing probability of Under - 1               (margin removed using the
               closing Over at the same line; with no line movement it is about minus the closing margin)
Exits with an error and writes nothing if a week's derived result differs from the result in
picks.json / corners.json.

Usage:  python pipeline/pnl.py [--book 1xbet] [--now 2026-12-12T12:00:00Z]
"""
import argparse
import csv
import json
import math
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKFILL = Path("enrichment") / "odds_api" / "backfill"
SOURCES = {"goals": "picks.json", "corners": "corners.json"}
PRIORITY = {"announce": 0, "backfill": 1}
SETTLED = ("under", "over", "void")
# corner counts below 4 that were checked against a match report and are real: (home, away, date)
VERIFIED_LOW_CORNERS = {("Nott'm Forest", "Chelsea", "2026-11-27")}


def _f(text):
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def load_prices(odds_dir, book):
    """Prices for one bookmaker from every season file in odds_dir/<book>/."""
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


def derive_status(results):
    if "over" in results:
        return "lost"
    if "pending" in results:
        return "pending"
    return "void" if "void" in results else "won"


def build(root, book, now):
    prices = load_prices(root / BACKFILL, book)
    legs, weeks, problems, warnings = [], [], [], []
    for market, fname in SOURCES.items():
        data = json.loads((root / "docs" / fname).read_text(encoding="utf-8"))
        for w in data["weeks"]:
            wl = []
            for p in w["picks"]:
                px = prices.get((market, w["model"], w["id"], p["home"], p["away"]), {})
                price = 1.0 if p["result"] == "void" else px.get("price")
                profit = None
                if price is not None:
                    profit = {"under": price - 1, "over": -1.0, "void": 0.0}.get(p["result"])
                closing = px.get("closing")
                closing_over = px.get("closing_over")
                played = p["result"] in ("under", "over")
                clv = (price / closing - 1) if (played and price and closing) else None
                novig = None
                if played and price and closing and closing_over:
                    fair_under = (1 / closing) / (1 / closing + 1 / closing_over)
                    novig = price * fair_under - 1
                if (market == "corners" and p.get("corners") is not None and p["corners"] < 4
                        and (p["home"], p["away"], p["date"]) not in VERIFIED_LOW_CORNERS):
                    warnings.append(f"suspect corner count {p['corners']}: {p['home']} v {p['away']} ({p['date']})")
                wl.append({"market": market, "model": w["model"], "week": w["id"], "home": p["home"], "away": p["away"],
                           "result": p["result"], "price": price, "price_source": px.get("source", ""),
                           "profit": profit, "clv": clv, "clv_novig": novig})
            derived = derive_status([l["result"] for l in wl])
            if derived != w["status"]:
                problems.append(f"{market} {w['id']}: derived {derived} but {fname} says {w['status']}")
            odds = None
            if derived in ("won", "void", "lost") and all(l["price"] is not None for l in wl):
                odds = math.prod(l["price"] for l in wl)      # combined odds if every leg is priced
            profit = -1.0 if derived == "lost" else (odds - 1 if odds and derived in ("won", "void") else None)
            weeks.append({"market": market, "model": w["model"], "id": w["id"], "status": derived,
                          "acc_odds": round(odds, 3) if odds else None,
                          "profit": None if profit is None else round(profit, 3),
                          "unpriced": derived in ("won", "void") and odds is None})
            legs += wl
    return legs, weeks, problems, warnings


def summarize(legs, weeks):
    settled = [l for l in legs if l["result"] in SETTLED]
    priced = [l for l in settled if l["price"] is not None]
    played = [l for l in priced if l["result"] != "void"]
    wins = sum(1 for l in played if l["result"] == "under")
    clv = [l["clv"] for l in legs if l["clv"] is not None]
    nv = [l["clv_novig"] for l in legs if l["clv_novig"] is not None]
    leg_profit = sum(l["profit"] for l in priced)
    fin = [w for w in weeks if w["status"] in ("won", "lost", "void")]
    counted = [w for w in fin if w["profit"] is not None]
    with_odds = [w for w in fin if w["acc_odds"]]
    acc_profit = sum(w["profit"] for w in counted)
    r = lambda x, n=3: None if x is None else round(x, n)
    return {
        "legs": {"settled": len(settled), "priced": len(priced), "unpriced": len(settled) - len(priced),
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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--book", default="1xbet")
    ap.add_argument("--now")
    args = ap.parse_args()
    root = Path(args.root)
    now = datetime.fromisoformat(args.now.replace("Z", "+00:00")) if args.now else datetime.now(timezone.utc)

    legs, weeks, problems, warnings = build(root, args.book, now)
    if problems:
        for p in problems:
            print(f"ERROR: {p}", file=sys.stderr)
        return 1

    out = {"generated": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "bookmaker": args.book,
           "stake": "1 unit per leg and per weekly accumulator; void leg = odds 1.0",
           "clv_note": ("clv = price taken / same bookmaker's last pre-kickoff price - 1 (margin on both sides); "
                        "clv_novig = price taken x fair closing probability - 1 (margin removed with the closing Over)"),
           "markets": {m: summarize([l for l in legs if l["market"] == m], [w for w in weeks if w["market"] == m]) for m in SOURCES},
           "models": {m: summarize([l for l in legs if l["model"] == m], [w for w in weeks if w["model"] == m])
                      for m in sorted({l["model"] for l in legs})},
           "weeks": weeks, "warnings": warnings}
    dest = root / "docs" / "pnl.json"
    dest.write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    for name, s in {**out["markets"], **out["models"]}.items():
        L, A = s["legs"], s["accumulators"]
        print(f"{name}: legs {L['wins']}/{L['priced']} won (needed {L['break_even_rate']}), ROI {L['roi']}, "
              f"unpriced {L['unpriced']}, CLV {L['clv_mean']} (no-vig {L['clv_novig_mean']}, n={L['clv_novig_n']}) "
              f"| accumulators {A['won']}W {A['lost']}L, profit {A['profit']}, unpriced {A['unpriced']}")
    for w in warnings:
        print(f"WARNING: {w}")
    return 0


if __name__ == "__main__":
    sys.exit(main())