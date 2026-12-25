"""Fetch results for PICKED games that football-data.co.uk has not published yet, using the Highlightly API.

Looks only at picks (goals and corners) whose kickoff was at least FINISHED_AFTER ago and that are missing
from alpha_source/. For each such game it asks Highlightly for the final score and, for corner picks, the
total corners. Results go to data/live_results.csv, which the validators use only as a fallback.

Needs the HIGHLIGHTLY_API_KEY environment variable (a GitHub secret). Without it the script does nothing.
Never put the key in the repo.

Usage:  python pipeline/fetch_live_results.py [--now 2026-11-22T20:00:00Z]
Exit codes: 0 always for API problems (they only print a warning); the picks just stay pending.
"""
import argparse
import csv
import json
import os
import sys
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from corner_model import load_corner_results
from live_results import read_live, write_live
from pick_model import kickoff_utc, load_results

BASE = "https://sports.highlightly.net"
ROOT = Path(__file__).resolve().parent.parent
LOGS = {"goals": ROOT / "data" / "picks_log.csv", "corners": ROOT / "data" / "corner_picks_log.csv"}
FINISHED_AFTER = timedelta(minutes=130)    # ask only about 2h10 after kickoff

# Highlightly team names that differ from football-data's names
ALIASES = {
    "Manchester United": "Man United", "Manchester City": "Man City", "Nottingham Forest": "Nott'm Forest",
    "Newcastle United": "Newcastle", "Hull City": "Hull", "Wolverhampton Wanderers": "Wolves",
    "Leicester City": "Leicester", "Norwich City": "Norwich", "West Bromwich Albion": "West Brom",
    "Luton Town": "Luton", "Tottenham Hotspur": "Tottenham", "West Ham United": "West Ham",
    "Brighton & Hove Albion": "Brighton", "Leeds United": "Leeds", "Coventry City": "Coventry",
    "Ipswich Town": "Ipswich", "Sheffield United": "Sheffield United",
}
norm = lambda name: ALIASES.get(name, name)


def api_get(path, key):
    req = urllib.request.Request(BASE + path, headers={"x-rapidapi-key": key, "User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.load(resp)


def find_corners(node, found):
    """Every 'Corners' value in a statistics response, in the order they appear (one per team)."""
    if isinstance(node, dict):
        if node.get("displayName") == "Corners" and isinstance(node.get("value"), (int, float)):
            found.append(int(node["value"]))
        for v in node.values():
            find_corners(v, found)
    elif isinstance(node, list):
        for v in node:
            find_corners(v, found)
    return found


def parse_score(text):
    try:
        home, away = (int(x) for x in str(text).split("-"))
    except ValueError:
        return None
    return home, away


def wanted(now):
    """Picked games with no football-data result yet, old enough to be finished."""
    have = {"goals": {(m["season"], m["home"], m["away"]) for m in load_results()},
            "corners": {(m["season"], m["home"], m["away"]) for m in load_corner_results()}}
    out = {}
    for kind, path in LOGS.items():
        if not path.exists():
            continue
        with open(path, encoding="utf-8", newline="") as f:
            for r in csv.DictReader(f):
                key = (r["season"], r["home"], r["away"])
                if r["picked"] != "1" or key in have[kind] or (r.get("league") or "E0") != "E0":   # others wait for football-data
                    continue
                if now < kickoff_utc(date.fromisoformat(r["date"]), r["time"]) + FINISHED_AFTER:
                    continue
                out.setdefault(key, {"date": r["date"], "goals": False, "corners": False})[kind] = True
    return out


def satisfied(row, need):
    if row is None:
        return False
    return (not need["goals"] or row["hg"] is not None) and (not need["corners"] or row["corners"] is not None)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--now", help="override the current time for testing")
    args = ap.parse_args()
    now = (datetime.fromisoformat(args.now.replace("Z", "+00:00")) if args.now
           else datetime.now(timezone.utc))

    key = os.environ.get("HIGHLIGHTLY_API_KEY", "").strip()
    if not key:
        print("HIGHLIGHTLY_API_KEY is not set; skipping live results")
        return 0

    live = read_live()
    todo = {k: need for k, need in wanted(now).items() if not satisfied(live.get(k), need)}
    if not todo:
        print("No live results needed")
        return 0

    by_date = {}
    for k, need in todo.items():
        by_date.setdefault(need["date"], []).append((k, need))

    fetched = 0
    for day, items in by_date.items():
        try:
            matches = api_get(f"/football/matches?leagueName={urllib.parse.quote('Premier League')}"
                              f"&countryName=England&date={day}", key)["data"]
        except Exception as e:                          # network or API problem: keep the picks pending
            print(f"WARNING: could not fetch matches for {day}: {e}")
            continue
        index = {(norm(m["homeTeam"]["name"]), norm(m["awayTeam"]["name"])): m for m in matches}

        for (season, home, away), need in items:
            m = index.get((home, away))
            if m is None:
                print(f"WARNING: no Highlightly match for {home} v {away} on {day} (check the name mapping)")
                continue
            state = m.get("state") or {}
            if not str(state.get("description", "")).lower().startswith("finished"):
                print(f"{home} v {away}: not finished yet ({state.get('description')})")
                continue
            score = parse_score((state.get("score") or {}).get("current"))
            if score is None:
                print(f"WARNING: could not read the score for {home} v {away}")
                continue

            row = live.get((season, home, away)) or {"date": day, "hg": None, "ag": None, "corners": None}
            row["hg"], row["ag"] = score
            if need["corners"] and row["corners"] is None:
                try:
                    values = find_corners(api_get(f"/football/statistics/{m['id']}", key), [])
                    if len(values) == 2:
                        row["corners"] = sum(values)
                    else:
                        print(f"WARNING: expected 2 corner values for {home} v {away}, found {values}")
                except Exception as e:
                    print(f"WARNING: could not fetch statistics for {home} v {away}: {e}")
            row["fetched_at"] = now.strftime("%Y-%m-%dT%H:%M:%SZ")
            live[(season, home, away)] = row
            fetched += 1
            print(f"{home} {score[0]}-{score[1]} {away}" + (f", {row['corners']} corners" if row["corners"] is not None else ""))

    if fetched:
        write_live(live)
    print(f"Live results fetched for {fetched} of {len(todo)} games")
    return 0


if __name__ == "__main__":
    sys.exit(main())