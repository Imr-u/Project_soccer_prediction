"""Slowly download API-Football match statistics for past Premier League seasons (free plan: 2022-2024).

Free plan limits: 100 requests per day, 10 per minute. This script stays under both and is RESUMABLE:
run it once a day and it carries on where it stopped. It uses about 1 request per season for the fixture
list, then 1 per match for the statistics (380 matches per season).

Output goes to enrichment/ at the repo root (NOT data/, so the workflow never commits it). Add this line to
.gitignore so it stays on your machine:   enrichment/

Setup (never put the key in a file or in the repo):
    export API_FOOTBALL_KEY="your key"
Usage:
    python3 pipeline/fetch_enrichment.py                 # up to 95 requests, then stops
    python3 pipeline/fetch_enrichment.py --max-requests 40
"""
import argparse
import csv
import json
import os
import sys
import time
import urllib.request
from pathlib import Path

BASE = "https://v3.football.api-sports.io"
LEAGUE = 39                                   # Premier League
SEASONS = [2022, 2023, 2024]                  # season = start year, so 2024 is 2024-25
PAUSE = 6.5                                   # seconds between requests (limit is 10 per minute)
OUT = Path(__file__).resolve().parent.parent / "enrichment"
FIXTURES_CSV = OUT / "api_football_fixtures.csv"
STATS_CSV = OUT / "api_football_stats.csv"

STAT_TYPES = ["Shots on Goal", "Shots off Goal", "Total Shots", "Blocked Shots", "Shots insidebox",
              "Shots outsidebox", "Fouls", "Corner Kicks", "Offsides", "Ball Possession", "Yellow Cards",
              "Red Cards", "Goalkeeper Saves", "Total passes", "Passes accurate", "Passes %",
              "expected_goals", "goals_prevented"]
col = lambda t: t.lower().replace(" ", "_").replace("%", "pct")
FIX_FIELDS = ["season", "fixture_id", "date", "home_id", "home", "away_id", "away", "hg", "ag", "status"]
STAT_FIELDS = (["season", "fixture_id", "date", "home", "away", "ok"]
               + [f"h_{col(t)}" for t in STAT_TYPES] + [f"a_{col(t)}" for t in STAT_TYPES])


def api_get(path, key):
    req = urllib.request.Request(BASE + path, headers={"x-apisports-key": key, "User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        remaining = resp.headers.get("x-ratelimit-requests-remaining")
        data = json.load(resp)
    if data.get("errors"):
        raise RuntimeError(f"API error: {data['errors']}")
    return data, remaining


def read_csv(path):
    if not Path(path).exists():
        return []
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def write_csv(path, fields, rows):
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def append_row(path, fields, row):
    new = not Path(path).exists()
    with open(path, "a", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, lineterminator="\n")
        if new:
            w.writeheader()
        w.writerow(row)


def clean(value):
    """None -> blank; '55%' -> '55'."""
    if value is None:
        return ""
    if isinstance(value, str) and value.endswith("%"):
        return value[:-1]
    return value


def parse_stats(fix, response):
    row = {"season": fix["season"], "fixture_id": fix["fixture_id"], "date": fix["date"],
           "home": fix["home"], "away": fix["away"], "ok": 0}
    for block in response:
        team_id = str(block["team"]["id"])
        side = "h" if team_id == fix["home_id"] else "a" if team_id == fix["away_id"] else None
        if side is None:
            continue
        stats = {s["type"]: s["value"] for s in block["statistics"]}
        for t in STAT_TYPES:
            row[f"{side}_{col(t)}"] = clean(stats.get(t))
        row["ok"] = 1
    return row


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-requests", type=int, default=95, help="stop after this many requests (daily limit is 100)")
    ap.add_argument("--seasons", type=int, nargs="+", default=SEASONS)
    args = ap.parse_args()

    key = os.environ.get("API_FOOTBALL_KEY", "").strip()
    if not key:
        print('API_FOOTBALL_KEY is not set. Run:  export API_FOOTBALL_KEY="your key"')
        return 1
    OUT.mkdir(parents=True, exist_ok=True)

    used = 0
    fixtures = read_csv(FIXTURES_CSV)
    have_seasons = {int(r["season"]) for r in fixtures}
    try:
        for season in args.seasons:                       # 1 request per season for the fixture list
            if season in have_seasons or used >= args.max_requests:
                continue
            data, _ = api_get(f"/fixtures?league={LEAGUE}&season={season}", key)
            used += 1
            for f in data["response"]:
                fixtures.append({"season": str(season), "fixture_id": str(f["fixture"]["id"]),
                                 "date": f["fixture"]["date"][:10],
                                 "home_id": str(f["teams"]["home"]["id"]), "home": f["teams"]["home"]["name"],
                                 "away_id": str(f["teams"]["away"]["id"]), "away": f["teams"]["away"]["name"],
                                 "hg": f["goals"]["home"], "ag": f["goals"]["away"],
                                 "status": f["fixture"]["status"]["short"]})
            write_csv(FIXTURES_CSV, FIX_FIELDS, fixtures)
            print(f"Season {season}: {len(data['response'])} fixtures saved")
            time.sleep(PAUSE)

        done = {r["fixture_id"] for r in read_csv(STATS_CSV)}
        todo = sorted((r for r in fixtures if int(r["season"]) in args.seasons
                       and r["status"] in ("FT", "AET", "PEN") and r["fixture_id"] not in done),
                      key=lambda r: r["date"])
        total = len(done) + len(todo)
        for r in todo:
            if used >= args.max_requests:
                break
            data, remaining = api_get(f"/fixtures/statistics?fixture={r['fixture_id']}", key)
            used += 1
            append_row(STATS_CSV, STAT_FIELDS, parse_stats(r, data["response"]))
            done.add(r["fixture_id"])
            if remaining is not None and str(remaining).isdigit() and int(remaining) <= 1:
                print("Daily limit reached, stopping")
                break
            time.sleep(PAUSE)
    except Exception as e:                                # network problem or daily limit: progress is already saved
        print(f"Stopped: {e}")

    print(f"Requests used this run: {used}. Match statistics saved: {len(read_csv(STATS_CSV))} of {total if 'total' in dir() else '?'}")
    print("Run it again tomorrow to continue.")
    return 0


if __name__ == "__main__":
    sys.exit(main())