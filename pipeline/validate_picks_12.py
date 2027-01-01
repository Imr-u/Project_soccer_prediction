"""Check logged "12" rounds against real results and write docs/picks12.json for the site.

A leg wins if the game did not end in a draw (a 12 bet), loses on a draw, is pending until played, and is void if
it was postponed for more than VOID_AFTER_DAYS. A round is lost as soon as one leg loses, pending while a leg is
unplayed, void if a leg was postponed for good, else won.

Only rounds with verdict PLAY are played for profit: their "status" is the real outcome. SKIP and NONE (warmup)
rounds get status "skipped"; their would-be result is kept in "outcome" so the skip rule can be checked.
Prices are the stored 1xbet "12" snapshots (odds_lookup.py). Any age counts; every game of a round (picked or
not) carries odds and age_hours, and a WARNING prints for a picked leg more than STALE_HOURS from the announcement.
Results come from football-data only for now (no live source), so a round settles about two days after play.
Exits with an error (writing nothing) if the log is wrong.

Usage:  python pipeline/validate_picks_12.py [--now 2026-12-20T12:00:00Z]
"""
import argparse
import csv
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from odds_lookup import (STALE_HOURS, covered, leg_price, load_odds, price_age_hours, price_warnings,
                         round_odds, stale_warnings)
from pick_12 import LEGS
from pick_model import kickoff_utc
from pooled import all_results

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "data" / "picks12_log.csv"
OUT = ROOT / "docs" / "picks12.json"
VOID_AFTER_DAYS = 14
VERDICTS = ("PLAY", "SKIP", "NONE")


def read_log(path):
    if not Path(path).exists():
        return []
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def check_log(log):
    problems, seen = [], set()
    for r in log:
        key = (r["model"], r["season"], r["home"], r["away"])
        if key in seen:
            problems.append(f"duplicate game in 12 log: {r['home']} v {r['away']} ({r['season']})")
        seen.add(key)
    batches = {}
    for r in log:
        batches.setdefault((r["model"], r["batch_id"]), []).append(r)
    for (model, bid), rows in batches.items():
        picked = [r for r in rows if r["picked"] == "1"]
        ranks = sorted(int(r["rank"]) for r in picked if r["rank"])
        if len(picked) != LEGS or ranks != list(range(1, LEGS + 1)):
            problems.append(f"12 round {bid}: expected picks ranked 1 to {LEGS}, found {len(picked)}, ranks {ranks}")
        if len({r["verdict"] for r in rows}) != 1 or rows[0]["verdict"] not in VERDICTS:
            problems.append(f"12 round {bid}: bad or mixed verdict {sorted({r['verdict'] for r in rows})}")
        for r in picked:
            announced = datetime.fromisoformat(r["announced_at"].replace("Z", "+00:00"))
            if announced >= kickoff_utc(date.fromisoformat(r["date"]), r["time"]):
                problems.append(f"12 round {bid}: {r['home']} v {r['away']} was announced after kickoff")
    return problems


def settle(hg, ag):
    return "loss" if hg == ag else "win"


def week_status(states):
    if "loss" in states:
        return "lost"
    if "pending" in states:
        return "pending"
    if "void" in states:
        return "void"
    return "won"


def _float(text):
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def price_and_age(odds, r, announced):
    """(stored 1xbet "12" price, hours between its fetch and the announcement), both None without a price."""
    price = leg_price(odds, "twelve", r["season"], r["home"], r["away"], announced)[0]
    if price is None:
        return None, None
    return price, price_age_hours(odds, "twelve", r["season"], r["home"], r["away"], announced)


def evaluate(log, results, now, odds=None):
    odds = odds or {}
    res = {(m["season"], m["home"], m["away"]): (m["hg"], m["ag"]) for m in results}
    batches = {}
    for r in log:
        batches.setdefault((r["model"], r["batch_id"]), []).append(r)

    weeks = []
    for (model, bid), rows in batches.items():
        announced = rows[0]["announced_at"]
        picks = []
        for r in sorted((r for r in rows if r["picked"] == "1"), key=lambda r: int(r["rank"])):
            score = res.get((r["season"], r["home"], r["away"]))
            kickoff = kickoff_utc(date.fromisoformat(r["date"]), r["time"])
            if score is not None:
                status = settle(*score)
            elif now > kickoff + timedelta(days=VOID_AFTER_DAYS):
                status = "void"
            else:
                status = "pending"
            price, age = price_and_age(odds, r, announced)
            picks.append({"date": r["date"], "time": r["time"], "home": r["home"], "away": r["away"], "league": r.get("league") or "E0",
                          "p_no_draw": _float(r["p_no_draw"]), "result": status,
                          "score": None if score is None else f"{score[0]}-{score[1]}",
                          "odds": price, "age_hours": age})
        outcome = week_status({p["result"] for p in picks})
        verdict = rows[0]["verdict"]
        played = verdict == "PLAY"
        games = []
        for r in sorted(rows, key=lambda r: (r["date"], r["time"])):
            score = res.get((r["season"], r["home"], r["away"]))
            price, age = price_and_age(odds, r, announced)
            games.append({"date": r["date"], "time": r["time"], "home": r["home"], "away": r["away"], "league": r.get("league") or "E0",
                          "p_no_draw": _float(r["p_no_draw"]), "picked": r["picked"] == "1",
                          "result": "pending" if score is None else settle(*score),
                          "score": None if score is None else f"{score[0]}-{score[1]}",
                          "odds": price, "age_hours": age})
        weeks.append({"id": bid, "model": model, "announced_at": announced, "verdict": verdict, "played": played,
                      "p_week": _float(rows[0]["p_week"]), "cutoff": _float(rows[0]["cutoff"]),
                      "short": rows[0]["short"] == "1", "status": outcome if played else "skipped",
                      "outcome": outcome, "games_total": len(rows), "picks": picks,
                      "stale": any(p["age_hours"] is not None and abs(p["age_hours"]) > STALE_HOURS for p in picks),
                      "odds": round_odds("twelve", [p["odds"] for p in picks], covered(odds, "twelve", rows), announced),
                      "games": games})
    latest = {}                                  # game -> (announced_at, model) of its newest round
    for r in sorted(log, key=lambda r: r["announced_at"]):
        latest[(r["season"], r["home"], r["away"])] = r["model"]
    for w in weeks:
        rows = batches[(w["model"], w["id"])]
        if any(latest[(r["season"], r["home"], r["away"])] != w["model"] for r in rows):
            w.update(status="replaced", played=False)
    weeks.sort(key=lambda w: (w["picks"][0]["date"] if w["picks"] else "", w["announced_at"]), reverse=True)
    return weeks


def summarize(weeks):
    weeks = [w for w in weeks if w["status"] != "replaced"]
    played = [w for w in weeks if w["played"]]
    skipped = [w for w in weeks if not w["played"]]
    won = sum(w["status"] == "won" for w in played)
    lost = sum(w["status"] == "lost" for w in played)
    s_won = sum(w["outcome"] == "won" for w in skipped)
    s_lost = sum(w["outcome"] == "lost" for w in skipped)
    return {"weeks_won": won, "weeks_lost": lost,
            "weeks_pending": sum(w["status"] == "pending" for w in played),
            "weeks_void": sum(w["status"] == "void" for w in played),
            "weeks_skipped": len(skipped),
            "win_rate": round(won / (won + lost), 3) if won + lost else None,
            "skipped_win_rate": round(s_won / (s_won + s_lost), 3) if s_won + s_lost else None}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--now", help="override the current time for testing")
    args = ap.parse_args()
    now = (datetime.fromisoformat(args.now.replace("Z", "+00:00")) if args.now else datetime.now(timezone.utc))

    log = read_log(LOG)
    problems = check_log(log)
    if problems:
        for p in problems:
            print(f"ERROR: {p}", file=sys.stderr)
        return 1

    weeks = evaluate(log, all_results(), now, load_odds())
    out = {"generated": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "legs": LEGS, "stale_hours": STALE_HOURS,
           "summary": summarize(weeks),
           "rule": "4 games with the highest market chance of no draw, priced 1.20 or more; played only when the round's win chance "
                   "is at or above the median of earlier rounds", "weeks": weeks}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    s = out["summary"]
    print(f"{len(weeks)} 12 rounds logged: played {s['weeks_won']} won, {s['weeks_lost']} lost, "
          f"{s['weeks_pending']} pending, {s['weeks_void']} void; {s['weeks_skipped']} skipped")
    marks = {"win": "✓", "loss": "✗", "pending": "·", "void": "-"}
    for w in weeks:
        o = w["odds"]
        tail = "" if not o else (f"   combined odds {o['combined']}" if o["combined"] else f"   no combined odds ({o['reason']})")
        print(f"  {w['id']}: {w['verdict']:4} {w['status']:8} {' '.join(marks[p['result']] for p in w['picks'])}{tail}")
    played_weeks = [w for w in weeks if w["played"]]
    for msg in price_warnings(played_weeks, "twelve") + stale_warnings(played_weeks, "twelve"):
        print(f"WARNING: {msg}")
        print(f"::warning::{msg}")
    return 0


if __name__ == "__main__":
    sys.exit(main())