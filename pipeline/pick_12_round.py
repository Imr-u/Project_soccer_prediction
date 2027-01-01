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

from odds_lookup import load_odds
from pick_12 import LEGS, MIN_PRICE, WEEK_SIZE, market
from pick_model import kickoff_utc, parse_date, season_of
from leagues import LEAGUES
from pooled import append_log, due_rounds, pooled_cutoff

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "data" / "fixtures_all.csv"
LOG = ROOT / "data" / "picks12_log.csv"
MODEL_NAME = "picks12-v2"        # v2: minimum leg price MIN_PRICE at Unibet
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


def unibet_prices():
    """{(season, home, away): 12 price} from the stored Unibet table."""
    out = {}
    for (book, season, home, away), row in load_odds().items():
        if book == "unibet" and row.get("odds_12"):
            out[(season, home, away)] = float(row["odds_12"])
    return out


def announce(now, cutoff, fixtures_path=FIXTURES, log_path=LOG, only=None, prices=None, replace=False):
    log = read_log(log_path)
    known = {(r["season"], r["home"], r["away"]) for r in log
             if not replace or r["model"] == MODEL_NAME}   # replace: games logged under an older model are redone
    if not Path(fixtures_path).exists():
        print("No fixtures file yet, nothing to announce")
        return "none"
    with open(fixtures_path, encoding="utf-8", newline="") as f:
        fixture_rows = [r for r in csv.DictReader(f) if (r.get("Div") or "").strip() in LEAGUES]
    if only is not None:                              # one block at a time
        keep = {(r["HomeTeam"], r["AwayTeam"]) for r in only}
        fixture_rows = [r for r in fixture_rows if (r["HomeTeam"], r["AwayTeam"]) in keep]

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

    def priced(g):                                     # prices=None means no floor
        return prices is None or prices.get((g["season"], g["home"], g["away"]), 0) >= MIN_PRICE

    if sum(priced(g) for g in eligible) < LEGS:
        print(f"Fewer than {LEGS} games priced {MIN_PRICE:.2f} or more; no 12 round")
        return "skipped"
    ranked = sorted(eligible, key=lambda g: (not priced(g), -g["p"], g["kickoff"], g["home"]))
    for i, g in enumerate(ranked, start=1):
        g["rank"], g["picked"] = i, int(i <= LEGS)
    p_week = math.prod(g["p"] for g in ranked[:LEGS])
    verdict = verdict_for(p_week, cutoff)

    batch_id = min(g["date"] for g in games).isoformat()
    taken = {r["batch_id"] for r in log}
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


def parse_date_iso(text):
    return datetime.strptime(text, "%Y-%m-%d").date()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--now", help="override the current time for testing, e.g. 2026-12-19T10:00:00Z")
    ap.add_argument("--force", action="store_true", help="announce on a day other than Tuesday or Friday")
    ap.add_argument("--replace-from", help="one-off: redo rounds logged under an older model, games from this date")
    args = ap.parse_args()
    now = (datetime.fromisoformat(args.now.replace("Z", "+00:00")) if args.now
           else datetime.now(timezone.utc))
    try:
        rounds = due_rounds(now, FIXTURES, args.force or bool(args.replace_from))
        if args.replace_from:
            start = parse_date_iso(args.replace_from)
            rounds = [[r for r in rows if parse_date(r["Date"]) >= start] for rows in rounds]
        prices = unibet_prices()
        if not rounds:
            print("No round is due")
        for rows in rounds:
            announce(now, pooled_cutoff({r["Div"] for r in rows}, MIN_PRICE), only=rows, prices=prices,
                     replace=bool(args.replace_from))
    except (ValueError, KeyError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())