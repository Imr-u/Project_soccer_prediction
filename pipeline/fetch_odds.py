"""Fetch Unibet pre-match odds from The Odds API for every league's upcoming games.

Games come from data/fixtures_all.csv (build_fixtures.py). One row per game in
alpha_source/odds/unibet/<season>.csv. A filled price is NEVER changed. A game with a blank wanted price
(12, Under 4.5, Under 10.5 corners) is asked again, for the missing markets only, at most once every
RETRY_EVERY and only until kickoff. An Under 4.5 price that build_fixtures.py already paid for is reused.

The 1xbet and Pinnacle tables next to it are frozen: they price the rounds announced before the switch.

Credits: 1 per market per game. Each API key has its own --max-credits cap and keeps RESERVE unspent.
Raw responses are saved in enrichment/the_odds_api/raw/, usage in enrichment/the_odds_api/usage_by_key.csv.

Usage:  python pipeline/fetch_odds.py [--now 2027-01-01T18:00:00Z] [--max-credits 100]
Exit codes: 0 ok, 1 a request failed or a key is missing (rows already collected are still saved).
"""
import argparse
import csv
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from leagues import LEAGUES
from pick_model import kickoff_utc, parse_date, season_of

ROOT = Path(__file__).resolve().parent.parent
BASE = "https://api.the-odds-api.com/v4"
BOOK = "unibet"
MARKET_COLUMNS = {"double_chance": ["odds_12"], "alternate_totals": ["odds_u45", "odds_o45"],
                  "alternate_totals_corners": ["odds_u105", "odds_o105"]}
PRICE_COLUMNS = [c for cols in MARKET_COLUMNS.values() for c in cols]
COLUMNS = ["season", "league", "event_id", "kickoff", "home", "away", "fetched_at"] + PRICE_COLUMNS + [
    "filled_at", "retried_at"]
USAGE_FIELDS = ["time", "key", "credits_this_run", "credits_remaining"]
TS = "%Y-%m-%dT%H:%M:%SZ"
RAW_TS = "%Y%m%dT%H%M%SZ"
MIN_LEAD = timedelta(minutes=10)
RETRY_EVERY = timedelta(hours=4)
RESERVE = 50


def scrub(text, key):
    text = str(text)
    return text.replace(key, "***") if key else text


def _int(text):
    try:
        return int(float(text))
    except (TypeError, ValueError):
        return None


def ts(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(timezone.utc)


def api_get(path, key, **params):
    url = f"{BASE}{path}?" + urllib.parse.urlencode({"apiKey": key, **params})
    req = urllib.request.Request(url, headers={"User-Agent": "soccer-prediction-pipeline"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            headers = {k.lower(): v for k, v in resp.headers.items()}
            return json.load(resp), headers
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code} on {path}: {scrub(e.read()[:300], key)}") from None
    except (urllib.error.URLError, TimeoutError) as e:
        raise RuntimeError(f"network error on {path}: {scrub(e, key)}") from None


def parse_event(data):
    """{column: price} from one game's Unibet odds."""
    out = {}
    for book in data.get("bookmakers", []):
        if book.get("key") != BOOK:
            continue
        for market in book.get("markets", []):
            for o in market.get("outcomes", []):
                key, name, point = market.get("key"), str(o.get("name", "")), o.get("point")
                col = None
                if key == "double_chance":
                    parts = name.split(" or ")
                    col = "odds_12" if len(parts) == 2 and "Draw" not in parts else None
                elif key == "alternate_totals" and point == 4.5:
                    col = {"Under": "odds_u45", "Over": "odds_o45"}.get(name)
                elif key == "alternate_totals_corners" and point == 10.5:
                    col = {"Under": "odds_u105", "Over": "odds_o105"}.get(name)
                if col:
                    out.setdefault(col, o["price"])
    return out


def read_table(path):
    if not path.exists():
        return []
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def write_table(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS, lineterminator="\n")
        w.writeheader()
        w.writerows(sorted(rows, key=lambda r: (r["kickoff"], r["home"])))
    os.replace(tmp, path)


def missing_markets(row):
    wanted = {"double_chance": "odds_12", "alternate_totals": "odds_u45", "alternate_totals_corners": "odds_u105"}
    return [m for m, c in wanted.items() if not row.get(c)]


def run(now, root=ROOT, max_credits=100, get=api_get, env=os.environ):
    fixtures = read_table(root / "data" / "fixtures_all.csv")
    odds_dir = root / "alpha_source" / "odds" / BOOK
    raw_dir = root / "enrichment" / "the_odds_api" / "raw"
    tables, jobs = {}, []
    for f in fixtures:
        lg = LEAGUES[f["Div"]]
        day = parse_date(f["Date"])
        kickoff = kickoff_utc(day, f["Time"])
        if kickoff - now < MIN_LEAD or not f.get("event_id"):
            continue
        season = season_of(day)
        if season not in tables:
            tables[season] = read_table(odds_dir / f"{season}.csv")
        row = next((r for r in tables[season] if (r["home"], r["away"]) == (f["HomeTeam"], f["AwayTeam"])), None)
        new = row is None
        if new:
            row = dict.fromkeys(COLUMNS, "")
            row.update(season=season, league=lg.div, event_id=f["event_id"], kickoff=kickoff.strftime(TS),
                       home=f["HomeTeam"], away=f["AwayTeam"], fetched_at=now.strftime(TS))
            tables[season].append(row)
        for c in ("odds_u45", "odds_o45"):
            if not row.get(c) and f.get(c):
                row[c] = f[c]
        need = missing_markets(row)
        if need and (not row["retried_at"] or now - ts(row["retried_at"]) >= RETRY_EVERY):
            jobs.append((not new, kickoff, lg, row, need))

    spent, remaining, errors = {}, {}, 0
    for _, _, lg, row, need in sorted(jobs, key=lambda j: j[:2]):
        key_name = lg.key_env
        key = env.get(key_name, "").strip()
        if not key:
            print(f"WARNING: {key_name} is not set; {row['home']} v {row['away']} not priced")
            errors += 1
            continue
        if spent.get(key_name, 0) + len(need) > max_credits:
            continue
        if key_name in remaining and remaining[key_name] - len(need) < RESERVE:
            continue
        try:
            data, headers = get(f"/sports/{lg.sport_key}/events/{row['event_id']}/odds", key,
                                markets=",".join(need), bookmakers=BOOK, oddsFormat="decimal", dateFormat="iso")
        except RuntimeError as e:
            print(f"WARNING: could not fetch {row['home']} v {row['away']}: {e}")
            errors += 1
            continue
        raw_dir.mkdir(parents=True, exist_ok=True)
        (raw_dir / f"{row['event_id']}_{now.strftime(RAW_TS)}.json").write_text(json.dumps(data), encoding="utf-8")
        spent[key_name] = spent.get(key_name, 0) + int(float(headers.get("x-requests-last") or len(need)))
        if headers.get("x-requests-remaining"):
            remaining[key_name] = int(float(headers["x-requests-remaining"]))
        filled = {c: v for c, v in parse_event(data).items() if not row.get(c)}
        row.update(filled)
        if filled and row["retried_at"]:
            row["filled_at"] = now.strftime(TS)
        row["retried_at"] = now.strftime(TS)

    for season, rows in tables.items():
        write_table(odds_dir / f"{season}.csv", rows)
    if spent:
        usage = root / "enrichment" / "the_odds_api" / "usage_by_key.csv"
        fresh = not usage.exists()
        usage.parent.mkdir(parents=True, exist_ok=True)
        with open(usage, "a", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=USAGE_FIELDS, lineterminator="\n")
            if fresh:
                w.writeheader()
            for k, v in spent.items():
                w.writerow({"time": now.strftime(TS), "key": k, "credits_this_run": v,
                            "credits_remaining": remaining.get(k, "")})
    left = sum(bool(missing_markets(r)) for rows in tables.values() for r in rows if ts(r["kickoff"]) > now)
    print(f"{len(jobs)} games due, credits used {spent or 0}, remaining {remaining or '?'}, "
          f"{left} upcoming games still missing a price")
    return 1 if errors else 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--now")
    ap.add_argument("--max-credits", type=int, default=100, help="cap per API key for this run")
    args = ap.parse_args()
    now = datetime.fromisoformat(args.now.replace("Z", "+00:00")) if args.now else datetime.now(timezone.utc)
    return run(now, max_credits=args.max_credits)


if __name__ == "__main__":
    sys.exit(main())
