"""Check logged picks against real results and write docs/picks.json for the site.

For each announced round: every picked game is under (4 goals or fewer), over (5+), pending, or void
(postponed more than VOID_AFTER_DAYS). A round is
    won      all 5 picks under        (counts +1)
    lost     any pick over            (known as soon as one goes over)
    void     no pick over, but one was postponed for good
    pending  otherwise
Every game also carries its Under 4.5 price (1xbet, from the stored Odds API snapshot), and a round carries the
combined odds of its picks. A stored price counts whatever its age: each pick carries age_hours (fetch time vs
announcement), and a WARNING prints for a price more than STALE_HOURS away. See odds_lookup.py.
A round announced since odds went live that ends up without a full set of prices prints a WARNING (the run
still succeeds).
It also checks the log itself and exits with an error (writing nothing) if something is wrong.

Usage:  python pipeline/validate_picks.py
"""
import argparse
import csv
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from live_results import read_live
from pooled import all_results
from odds_lookup import (STALE_HOURS, covered, leg_price, load_odds, price_age_hours, price_warnings,
                         round_odds, stale_warnings)
from pick_model import MODEL_NAME, PICKS, UNDER_MAX, backtest, kickoff_utc, load_results

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "data" / "picks_log.csv"
OUT = ROOT / "docs" / "picks.json"
VOID_AFTER_DAYS = 14


def read_log(path):
    if not Path(path).exists():
        return []
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def check_log(log):
    """Return a list of problems found in the log."""
    problems = []
    seen = set()
    for r in log:
        key = (r["season"], r["home"], r["away"])
        if key in seen:
            problems.append(f"duplicate game in log: {r['home']} v {r['away']} ({r['season']})")
        seen.add(key)

    batches = {}
    for r in log:
        batches.setdefault((r["model"], r["batch_id"]), []).append(r)
    for (model, bid), rows in batches.items():
        picked = [r for r in rows if r["picked"] == "1"]
        ranks = sorted(int(r["rank"]) for r in picked if r["rank"])
        if len(picked) != PICKS or ranks != list(range(1, PICKS + 1)):
            problems.append(f"round {bid} ({model}): expected picks ranked 1 to {PICKS}, found {len(picked)} picks, ranks {ranks}")
        for r in picked:
            announced = datetime.fromisoformat(r["announced_at"].replace("Z", "+00:00"))
            if announced >= kickoff_utc(date.fromisoformat(r["date"]), r["time"]):
                problems.append(f"round {bid}: {r['home']} v {r['away']} was announced after kickoff")
    return problems


def game_row(r, res, price=None):
    """One game of a round (picked or not) for the site, with its score once played and its price if it has one."""
    got = res.get((r["season"], r["home"], r["away"]))
    return {"date": r["date"], "time": r["time"], "home": r["home"], "away": r["away"], "league": r.get("league") or "E0",
            "p_under": float(r["p_under"]), "picked": r["picked"] == "1", "odds": price,
            "result": ("under" if sum(got) <= UNDER_MAX else "over") if got else "pending",
            "score": f"{got[0]}-{got[1]}" if got else None}


def evaluate(log, results, now, odds=None):
    odds = odds or {}
    res = {(m["season"], m["home"], m["away"]): (m["hg"], m["ag"]) for m in results}
    provisional = set()
    for key, v in read_live().items():            # fast results for picked games football-data hasn't published yet
        if v["hg"] is None:
            continue
        if key not in res:
            res[key] = (v["hg"], v["ag"])
            provisional.add(key)
        elif res[key] != (v["hg"], v["ag"]):
            print(f"WARNING: live score and football-data disagree for {key[1]} v {key[2]}: "
                  f"{v['hg']}-{v['ag']} vs {res[key][0]}-{res[key][1]} (football-data is used)")
    batches = {}
    for r in log:
        batches.setdefault((r["model"], r["batch_id"]), []).append(r)

    weeks = []
    for (model, bid), rows in batches.items():
        announced = rows[0]["announced_at"]
        price_of = lambda r: leg_price(odds, "goals", r["season"], r["home"], r["away"], announced)[0]
        picks = []
        for r in sorted((r for r in rows if r["picked"] == "1"), key=lambda r: int(r["rank"])):
            kickoff = kickoff_utc(date.fromisoformat(r["date"]), r["time"])
            got = res.get((r["season"], r["home"], r["away"]))
            if got:
                status, score = ("under" if sum(got) <= UNDER_MAX else "over"), f"{got[0]}-{got[1]}"
            elif now > kickoff + timedelta(days=VOID_AFTER_DAYS):
                status, score = "void", None
            else:
                status, score = "pending", None
            price = price_of(r)
            age = price_age_hours(odds, "goals", r["season"], r["home"], r["away"], announced)
            picks.append({"date": r["date"], "time": r["time"], "home": r["home"], "away": r["away"], "league": r.get("league") or "E0",
                          "exp_goals": float(r["exp_goals"]), "p_under": float(r["p_under"]),
                          "odds": price, "age_hours": age if price is not None else None,
                          "result": status, "score": score,
                          "provisional": (r["season"], r["home"], r["away"]) in provisional})
        states = {p["result"] for p in picks}
        status = ("lost" if "over" in states else "void" if "void" in states
                  else "pending" if "pending" in states else "won")
        weeks.append({"id": bid, "model": model, "announced_at": announced,
                      "status": status, "games_total": len(rows), "picks": picks,
                      "stale": any(p["age_hours"] is not None and abs(p["age_hours"]) > STALE_HOURS for p in picks),
                      "odds": round_odds("goals", [p["odds"] for p in picks], covered(odds, "goals", rows), announced),
                      "games": [game_row(r, res, price_of(r)) for r in sorted(rows, key=lambda r: (r["date"], r["time"]))]})
    weeks.sort(key=lambda w: (w["picks"][0]["date"] if w["picks"] else "", w["announced_at"]), reverse=True)
    return weeks


def summarize(weeks):
    count = {s: sum(1 for w in weeks if w["status"] == s) for s in ("won", "lost", "pending", "void")}
    finished = count["won"] + count["lost"]
    return {"weeks_won": count["won"], "weeks_lost": count["lost"], "weeks_pending": count["pending"],
            "weeks_void": count["void"], "win_rate": round(count["won"] / finished, 3) if finished else None}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--now", help="override the current time for testing")
    args = ap.parse_args()
    now = (datetime.fromisoformat(args.now.replace("Z", "+00:00")) if args.now
           else datetime.now(timezone.utc))

    log, results = read_log(LOG), all_results()
    problems = check_log(log)
    if problems:
        for p in problems:
            print(f"ERROR: {p}", file=sys.stderr)
        return 1

    weeks = evaluate(log, results, now, load_odds())
    out = {"generated": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "model": MODEL_NAME, "line": 4.5, "picks_per_week": PICKS,
           "stale_hours": STALE_HOURS, "summary": summarize(weeks), "backtest": backtest(load_results()), "weeks": weeks}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    s = out["summary"]
    print(f"{len(weeks)} rounds logged: {s['weeks_won']} won, {s['weeks_lost']} lost, "
          f"{s['weeks_pending']} pending, {s['weeks_void']} void")
    for w in weeks:
        marks = " ".join({"under": "✓", "over": "✗", "pending": "·", "void": "-"}[p["result"]] for p in w["picks"])
        o = w.get("odds")
        tail = "" if not o else (f"   combined odds {o['combined']}" if o["combined"] else f"   no combined odds ({o['reason']})")
        print(f"  {w['id']}: {w['status']:7} {marks}{tail}")
    for msg in price_warnings(weeks, "goals") + stale_warnings(weeks, "goals"):
        print(f"WARNING: {msg}")
        print(f"::warning::{msg}")
    return 0


if __name__ == "__main__":
    sys.exit(main())