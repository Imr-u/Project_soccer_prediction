"""Announce this round's "12" picks: the 4 games with the highest market chance of NO draw, plus a PLAY/SKIP verdict.

The verdict follows pick_12.py: PLAY when the round's win chance (product of the 4 chances) is at or above the median
of all completed earlier rounds, SKIP when below, NONE while fewer than WARMUP_WEEKS rounds of history exist.
The verdict and the cutoff are stored in the log and never edited. Skipped rounds are logged too, so the rule can
be checked later.

Reads data/fixtures.csv (needs the 1X2 odds columns), appends one row per game to data/picks12_log.csv.
Games already in the log belong to an announced round and are left alone.

Usage:  python pipeline/pick_12_round.py [--now 2026-12-19T10:00:00Z]
Exit codes: 0 = fine (announced, or nothing to announce), 1 = bad input
"""
import argparse
import csv
import math
import sys
from datetime import datetime, timezone
from pathlib import Path

from pick_12 import LEGS, WEEK_SIZE, market
from pick_model import kickoff_utc, parse_date, season_of
from leagues import LEAGUES
from pooled import announce_day, append_log, pooled_cutoff

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "data" / "fixtures_all.csv"
LOG = ROOT / "data" / "picks12_log.csv"
MODEL_NAME = "picks12-v1"
MIN_GAMES = 8
LOG_FIELDS = ["batch_id", "model", "announced_at", "season", "date", "time", "home", "away",
              "p_no_draw", "rank", "picked", "p_week", "cutoff", "verdict", "short", "league", "source"]


def read_log(log_path):
    if not Path(log_path).exists():
        return []
    with open(log_path, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def verdict_for(p_week, cutoff):
    if cutoff is None:
        return "NONE"
    return "PLAY" if p_week >= cutoff else "SKIP"


def announce(now, cutoff, fixtures_path=FIXTURES, log_path=LOG):
    log = read_log(log_path)
    known = {(r["season"], r["home"], r["away"]) for r in log}
    if not Path(fixtures_path).exists():
        print("No fixtures file yet, nothing to announce")
        return "none"
    with open(fixtures_path, encoding="utf-8", newline="") as f:
        fixture_rows = [r for r in csv.DictReader(f) if (r.get("Div") or "").strip() in LEAGUES]

    games = []
    for r in fixture_rows:
        d = parse_date(r["Date"])
        p, _ = market(r)
        g = {"date": d, "time": (r.get("Time") or "").strip(), "season": season_of(d),
             "home": r["HomeTeam"].strip(), "away": r["AwayTeam"].strip(), "p": p,
             "league": r["Div"].strip(), "source": r.get("src_1x2") or "football-data"}
        if (g["season"], g["home"], g["away"]) in known:
            continue
        g["kickoff"] = kickoff_utc(d, g["time"])
        games.append(g)

    with_odds = [g for g in games if g["p"] is not None]
    if len(with_odds) < MIN_GAMES:
        print(f"{len(with_odds)} new games with 1X2 odds (need {MIN_GAMES}); nothing to announce")
        return "none"
    eligible = [g for g in with_odds if g["kickoff"] > now]
    if len(eligible) < MIN_GAMES:
        print(f"Only {len(eligible)} games with odds have not kicked off (need {MIN_GAMES}); skipping this round")
        return "skipped"

    ranked = sorted(eligible, key=lambda g: (-g["p"], g["kickoff"], g["home"]))
    for i, g in enumerate(ranked, start=1):
        g["rank"], g["picked"] = i, int(i <= LEGS)
    p_week = math.prod(g["p"] for g in ranked[:LEGS])
    verdict = verdict_for(p_week, cutoff)

    batch_id = min(g["date"] for g in games).isoformat()
    taken = {r["batch_id"] for r in log if r["model"] == MODEL_NAME}
    base, suffix = batch_id, 1
    while batch_id in taken:
        suffix += 1
        batch_id = f"{base}-{suffix}"

    announced_at = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    append_log(log_path, LOG_FIELDS, [{"batch_id": batch_id, "model": MODEL_NAME, "announced_at": announced_at,
                        "season": g["season"], "date": g["date"].isoformat(), "time": g["time"],
                        "home": g["home"], "away": g["away"],
                        "p_no_draw": "" if g["p"] is None else round(g["p"], 4),
                        "rank": g.get("rank", ""), "picked": g.get("picked", 0),
                        "p_week": round(p_week, 4), "cutoff": "" if cutoff is None else round(cutoff, 4),
                        "verdict": verdict, "short": int(len(games) < WEEK_SIZE),
                        "league": g["league"], "source": g["source"]}
        for g in sorted(games, key=lambda g: (g["kickoff"], g["home"]))])

    print(f"Announced 12 round {batch_id} ({MODEL_NAME}): {len(games)} games, {LEGS} picks, "
          f"week win chance {p_week:.1%}, cutoff {'n/a' if cutoff is None else f'{cutoff:.1%}'} -> {verdict}")
    for g in ranked[:LEGS]:
        print(f"  {g['rank']}. {g['home']} v {g['away']} ({g['date']:%d %b} {g['time']}): "
              f"no-draw chance {100 * g['p']:.1f}%")
    return "announced"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--now", help="override the current time for testing, e.g. 2026-12-19T10:00:00Z")
    ap.add_argument("--force", action="store_true", help="announce on a day other than Tuesday or Friday")
    args = ap.parse_args()
    now = (datetime.fromisoformat(args.now.replace("Z", "+00:00")) if args.now
           else datetime.now(timezone.utc))
    if not (args.force or announce_day(now)):
        print("Rounds are announced on Tuesdays and Fridays; nothing to announce")
        return 0
    try:
        divs = set()                                   # compare with past rounds of the same leagues
        if FIXTURES.exists():
            with open(FIXTURES, encoding="utf-8", newline="") as fh:
                divs = {r["Div"] for r in csv.DictReader(fh)}
        cutoff = pooled_cutoff(divs)
        announce(now, cutoff)
    except (ValueError, KeyError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())