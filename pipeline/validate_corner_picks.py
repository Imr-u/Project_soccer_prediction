"""Check logged corner picks against real corner counts and write docs/corners.json for the site.

Each picked game is settled against its round's line (corner_model.LINES, by model):
    under    the leg wins
    push     exactly on a whole-number line (corners-v2, 11 corners): stake refunded, odds 1.0
    over     the leg loses
    pending  not played yet
    void     postponed more than VOID_AFTER_DAYS
A round is
    lost     any pick over            (known as soon as one goes over)
    pending  nothing over, but a pick is not played yet
    void     nothing over, and a pick was postponed for good OR every pick was refunded (all pushes)
    won      nothing over, and at least one pick won
Rounds on the 11.0 line (corners-v2) also carry each game's Under 11.0 price (Pinnacle, from the stored Odds API
snapshot) and the round's combined odds. Rounds on the 11.5 line never get odds: that is a different bet.
A stored price counts whatever its age: each pick carries age_hours (fetch time vs announcement), and a WARNING
prints for a price more than STALE_HOURS away. See odds_lookup.py.
A corners-v2 round announced since odds went live that ends up without a full set of prices prints a WARNING
(the run still succeeds).
It also checks the log itself and exits with an error (writing nothing) if something is wrong.

Usage:  python pipeline/validate_corner_picks.py [--now 2026-11-30T12:00:00Z]
"""
import argparse
import csv
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from corner_model import LEGS, LINES, MODEL_NAME, UNDER_LINE, backtest, load_corner_results, settle
from live_results import read_live
from pooled import all_corner_results
from odds_lookup import (CORNER_LINES, STALE_HOURS, covered, leg_price, load_odds, price_age_hours, price_warnings,
                         round_odds, stale_warnings)
from pick_model import kickoff_utc

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "data" / "corner_picks_log.csv"
OUT = ROOT / "docs" / "corners.json"
VOID_AFTER_DAYS = 14


def read_log(path):
    if not Path(path).exists():
        return []
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def check_log(log):
    """Return a list of problems found in the log."""
    problems, seen = [], set()
    for r in log:
        key = (r["season"], r["home"], r["away"])
        if key in seen:
            problems.append(f"duplicate game in corner log: {r['home']} v {r['away']} ({r['season']})")
        seen.add(key)

    batches = {}
    for r in log:
        batches.setdefault((r["model"], r["batch_id"]), []).append(r)
    for (model, bid), rows in batches.items():
        if model not in LINES:
            problems.append(f"corner round {bid}: unknown model {model!r} (no line defined in corner_model.LINES)")
        picked = [r for r in rows if r["picked"] == "1"]
        ranks = sorted(int(r["rank"]) for r in picked if r["rank"])
        if len(picked) != LEGS or ranks != list(range(1, LEGS + 1)):
            problems.append(f"corner round {bid} ({model}): expected picks ranked 1 to {LEGS}, "
                            f"found {len(picked)} picks, ranks {ranks}")
        for r in picked:
            announced = datetime.fromisoformat(r["announced_at"].replace("Z", "+00:00"))
            if announced >= kickoff_utc(date.fromisoformat(r["date"]), r["time"]):
                problems.append(f"corner round {bid}: {r['home']} v {r['away']} was announced after kickoff")
    return problems


def game_row(r, res, price=None):
    """One game of a round (picked or not) for the site, with its corner count once played and its price if any."""
    corners = res.get((r["season"], r["home"], r["away"]))
    p = r["p_over25"]
    return {"date": r["date"], "time": r["time"], "home": r["home"], "away": r["away"], "league": r.get("league") or "E0",
            "p_over25": float(p) if p != "" else None, "picked": r["picked"] == "1", "odds": price,
            "result": "pending" if corners is None else settle(corners, LINES[r["model"]]),
            "corners": corners}


def week_status(states):
    if "over" in states:
        return "lost"
    if "pending" in states:
        return "pending"
    if "void" in states or states == {"push"}:
        return "void"
    return "won"


def evaluate(log, results, now, odds=None):
    odds = odds or {}
    res = {(m["season"], m["home"], m["away"]): m["corners"] for m in results}
    provisional = set()
    for key, v in read_live().items():            # fast results for picked games football-data hasn't published yet
        if v["corners"] is None:
            continue
        if key not in res:
            res[key] = v["corners"]
            provisional.add(key)
        elif res[key] != v["corners"]:
            print(f"WARNING: live corners and football-data disagree for {key[1]} v {key[2]}: "
                  f"{v['corners']} vs {res[key]} (football-data is used)")
    batches = {}
    for r in log:
        batches.setdefault((r["model"], r["batch_id"]), []).append(r)

    weeks = []
    for (model, bid), rows in batches.items():
        line = LINES[model]
        announced = rows[0]["announced_at"]
        priced = line in CORNER_LINES                                # 11.0 and 10.5 have a price source
        price_of = ((lambda r: leg_price(odds, "corners", r["season"], r["home"], r["away"], announced, line)[0])
                    if priced else (lambda r: None))
        picks = []
        for r in sorted((r for r in rows if r["picked"] == "1"), key=lambda r: int(r["rank"])):
            kickoff = kickoff_utc(date.fromisoformat(r["date"]), r["time"])
            corners = res.get((r["season"], r["home"], r["away"]))
            if corners is not None:
                status = settle(corners, line)
            elif now > kickoff + timedelta(days=VOID_AFTER_DAYS):
                status = "void"
            else:
                status = "pending"
            price = price_of(r)
            age = price_age_hours(odds, "corners", r["season"], r["home"], r["away"], announced, line)
            picks.append({"date": r["date"], "time": r["time"], "home": r["home"], "away": r["away"], "league": r.get("league") or "E0",
                          "p_over25": float(r["p_over25"]), "odds": price,
                          "age_hours": age if price is not None else None, "result": status, "corners": corners,
                          "provisional": (r["season"], r["home"], r["away"]) in provisional})
        weeks.append({"id": bid, "model": model, "line": line, "announced_at": announced,
                      "status": week_status({p["result"] for p in picks}), "games_total": len(rows), "picks": picks,
                      "stale": any(p["age_hours"] is not None and abs(p["age_hours"]) > STALE_HOURS for p in picks),
                      "odds": round_odds("corners", [p["odds"] for p in picks], priced and covered(odds, "corners", rows, line), announced, line),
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

    log, results = read_log(LOG), all_corner_results()
    problems = check_log(log)
    if problems:
        for p in problems:
            print(f"ERROR: {p}", file=sys.stderr)
        return 1

    weeks = evaluate(log, results, now, load_odds())
    out = {"generated": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "model": MODEL_NAME, "line": UNDER_LINE,
           "legs": LEGS, "stale_hours": STALE_HOURS, "summary": summarize(weeks), "backtest": backtest(load_corner_results()),
           "weeks": weeks}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    s, bt = out["summary"], out["backtest"]
    print(f"{len(weeks)} corner rounds logged: {s['weeks_won']} won, {s['weeks_lost']} lost, "
          f"{s['weeks_pending']} pending, {s['weeks_void']} void")
    marks_map = {"under": "✓", "push": "=", "over": "✗", "pending": "·", "void": "-"}
    for w in weeks:
        marks = " ".join(marks_map[p["result"]] for p in w["picks"])
        o = w.get("odds")
        tail = "" if not o else (f"   combined odds {o['combined']}" if o["combined"] else f"   no combined odds ({o['reason']})")
        print(f"  {w['id']}: {w['status']:7} {marks}   (line {w['line']}){tail}")
    for msg in price_warnings(weeks, "corners") + stale_warnings(weeks, "corners"):
        print(f"WARNING: {msg}")
        print(f"::warning::{msg}")
    if bt:
        print(f"Backtest over {bt['weeks']} weeks since {bt['since']}: {bt['model_weeks_won_pct']}% of weeks with no pick over "
              f"(random picks {bt['random_weeks_won_pct']}%); per game {bt['model_leg_hit_pct']}% "
              f"vs {bt['other_games_hit_pct']}% for the other games")
    return 0


if __name__ == "__main__":
    sys.exit(main())