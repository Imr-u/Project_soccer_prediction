"""Fetch pre-match odds for the current and upcoming games from The Odds API (v4).

This is the live odds source. OddsPapi is archive-only and nothing here depends on it.

Which games: the games in data/fixtures.csv (football-data's upcoming round) that have not kicked off and have
no row in the odds tables yet. Each game is fetched ONCE, so the stored price is the price when the fixture
first appeared and is never changed afterwards. Re-running costs no credits when there is nothing new.

Output: one row per match per bookmaker in alpha_source/odds/<bookmaker>/<season>.csv, columns
    season, event_id, kickoff, home, away, fetched_at, odds_12, odds_u45, odds_o45, odds_u11, odds_o11, corners_line
  odds_12   double chance "home or away" (no draw)
  odds_u45 / odds_o45   Under / Over 4.5 goals
  odds_u11 / odds_o11   Under / Over 11.0 corners (an Asian line: exactly 11 refunds the stake)
  corners_line          11.0 when the corners prices are present
A blank means that bookmaker did not offer it. Team names are stored in football-data's spelling (teams.py).
Bookmakers: onexbet (saved as 1xbet) and pinnacle. In the data checked by hand, 1xbet had 12 and Under 4.5 but
no corners market; Pinnacle had corners but no 4.5 goals line.

Credits: each market on one game costs 1 credit (3 markets = 3 credits per game, about 30 per round). The run
stops at --max-credits and whenever fewer than RESERVE credits remain. Raw responses are saved in
enrichment/the_odds_api/raw/ so the tables can be rebuilt for free with --reparse, and every run is logged in
enrichment/the_odds_api/usage.csv.

Needs THE_ODDS_API_KEY (a GitHub secret). Without it the script does nothing. The key is removed from any
error text before printing.

Usage:  python pipeline/fetch_odds.py [--now 2026-12-12T12:00:00Z] [--max-credits 40] [--reparse]
Exit codes: 0 ok, 1 if an API call failed (rows already collected are still saved). An unknown team name raises.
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
from pick_model import LONDON, kickoff_utc, parse_date, season_of
from teams import canon
from update_results import LEAGUE

ROOT = Path(__file__).resolve().parent.parent
BASE = "https://api.the-odds-api.com/v4"
SPORT = "soccer_epl"
BOOK_KEYS = {"onexbet": "1xbet", "pinnacle": "pinnacle"}       # The Odds API key -> our bookmaker name
BOOKS = list(BOOK_KEYS.values())
MARKETS = ["double_chance", "alternate_totals", "alternate_totals_corners"]
GOALS_LINE = 4.5
CORNERS_LINE = 11.0
PRICE_COLUMNS = ["odds_12", "odds_u45", "odds_o45", "odds_u11", "odds_o11"]
COLUMNS = ["season", "event_id", "kickoff", "home", "away", "fetched_at"] + PRICE_COLUMNS + ["corners_line"]
USAGE_FIELDS = ["time", "events_fetched", "credits_this_run", "credits_remaining"]
MIN_LEAD = timedelta(minutes=10)                               # do not fetch games that are about to start
RESERVE = 50                                                   # never spend the last credits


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


# ---------- parsing (no network) ----------

def column_for(market, outcome):
    """Which table column an outcome belongs to, or None if we do not use it."""
    name, point = str(outcome.get("name", "")), outcome.get("point")
    if market == "double_chance":
        parts = [p.strip() for p in name.split(" or ")]
        if len(parts) == 2 and "Draw" not in parts:
            return "odds_12"
    elif market == "alternate_totals" and point is not None and abs(float(point) - GOALS_LINE) < 1e-9:
        return {"Under": "odds_u45", "Over": "odds_o45"}.get(name)
    elif market == "alternate_totals_corners" and point is not None and abs(float(point) - CORNERS_LINE) < 1e-9:
        return {"Under": "odds_u11", "Over": "odds_o11"}.get(name)
    return None


def parse_event(data):
    """{our bookmaker name: {column: price}} from one game's odds response. Unknown bookmakers are ignored."""
    out = {}
    for bk in data.get("bookmakers", []):
        book = BOOK_KEYS.get(bk.get("key"))
        if book is None:
            continue
        cols = out.setdefault(book, {})
        for mk in bk.get("markets", []):
            for o in mk.get("outcomes", []):
                col = column_for(mk.get("key"), o)
                if col and col not in cols:
                    cols[col] = float(o["price"])
    return out


def make_row(season, event_id, kickoff, home, away, fetched_at, prices):
    row = {c: "" for c in COLUMNS}
    row.update(season=season, event_id=event_id, kickoff=kickoff.strftime("%Y-%m-%dT%H:%M:%SZ"),
               home=home, away=away, fetched_at=fetched_at.strftime("%Y-%m-%dT%H:%M:%SZ"))
    row.update({k: v for k, v in prices.items() if k in PRICE_COLUMNS})
    if "odds_u11" in prices:
        row["corners_line"] = CORNERS_LINE
    return row


# ---------- tables ----------

def read_table(path):
    if not Path(path).exists():
        return []
    with open(path, encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames != COLUMNS:
            sys.exit(f"ERROR: {path} does not have the odds-table columns. If it holds the old OddsPapi backfill, "
                     "move it first: git mv alpha_source/odds enrichment/odds_api/backfill")
        return list(reader)


def write_table(path, rows):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = sorted(rows, key=lambda r: (r["kickoff"], r["home"]))
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, path)


def load_tables(odds_dir):
    tables = {}
    for book in BOOKS:
        for path in sorted((Path(odds_dir) / book).glob("*.csv")):
            tables[(book, path.stem)] = read_table(path)
    return tables


def upcoming_games(fixtures_path, now):
    """Games in the fixtures file that have not started, with football-data's team names."""
    games = []
    if not Path(fixtures_path).exists():
        return games
    with open(fixtures_path, encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            if (r.get("Div") or "").strip() != LEAGUE:
                continue
            d = parse_date(r["Date"])
            ko = kickoff_utc(d, (r.get("Time") or "").strip())
            if ko - now < MIN_LEAD:
                continue
            games.append({"season": season_of(d), "kickoff": ko,
                          "home": canon(r["HomeTeam"], "football-data"), "away": canon(r["AwayTeam"], "football-data")})
    return games


def reparse(root, odds_dir):
    """Rebuild table rows from the saved raw responses (0 credits). The earliest response per game is used."""
    raw_dir = root / "enrichment" / "the_odds_api" / "raw"
    first = {}
    for p in sorted(raw_dir.glob("*.json")):
        eid, stamp = p.stem.rsplit("_", 1)
        first.setdefault(eid, (stamp, p))
    tables = load_tables(odds_dir)
    rebuilt = 0
    for eid, (stamp, p) in first.items():
        data = json.loads(p.read_text(encoding="utf-8"))
        prices = parse_event(data)
        if not any(prices.values()):
            continue
        home, away = canon(data["home_team"], "the-odds-api"), canon(data["away_team"], "the-odds-api")
        kickoff = ts(data["commence_time"])
        season = season_of(kickoff.astimezone(LONDON).date())
        fetched_at = datetime.strptime(stamp, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        for book in BOOKS:
            rows = tables.setdefault((book, season), [])
            rows[:] = [r for r in rows if r["event_id"] != eid]
            rows.append(make_row(season, eid, kickoff, home, away, fetched_at, prices.get(book, {})))
        rebuilt += 1
    for (book, season), rows in tables.items():
        write_table(odds_dir / book / f"{season}.csv", rows)
    print(f"Rebuilt {rebuilt} games from {len(first)} saved responses")
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--now", help="override the current time for testing")
    ap.add_argument("--max-credits", type=int, default=40, help="credit cap for this run")
    ap.add_argument("--reparse", action="store_true", help="rebuild the tables from saved responses, 0 credits")
    args = ap.parse_args()
    root = Path(args.root)
    odds_dir = root / "alpha_source" / "odds"
    now = (datetime.fromisoformat(args.now.replace("Z", "+00:00")) if args.now else datetime.now(timezone.utc))

    if args.reparse:
        return reparse(root, odds_dir)

    key = os.environ.get("THE_ODDS_API_KEY", "").strip()
    if not key:
        print("THE_ODDS_API_KEY is not set; skipping odds fetch")
        return 0

    tables = load_tables(odds_dir)
    known = {(r["season"], r["home"], r["away"]) for rows in tables.values() for r in rows}
    todo = [g for g in upcoming_games(root / "data" / "fixtures.csv", now)
            if (g["season"], g["home"], g["away"]) not in known]
    if not todo:
        print("No new games to price")
        return 0

    events, headers = api_get(f"/sports/{SPORT}/events", key, dateFormat="iso")        # costs 0 credits
    remaining = _int(headers.get("x-requests-remaining"))
    index = {}
    for ev in events:                           # an unknown team name raises UnknownTeam and fails the run
        index[(canon(ev["home_team"], "the-odds-api"), canon(ev["away_team"], "the-odds-api"))] = ev

    raw_dir = root / "enrichment" / "the_odds_api" / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    credits, fetched, errors, touched = 0, 0, 0, set()
    for g in todo:
        ev = index.get((g["home"], g["away"]))
        if ev is None or abs(ts(ev["commence_time"]) - g["kickoff"]) > timedelta(days=1):
            print(f"WARNING: no Odds API event for {g['home']} v {g['away']}; will retry next run")
            continue
        if credits + len(MARKETS) > args.max_credits:
            print(f"Stopping: --max-credits {args.max_credits} reached")
            break
        if remaining is not None and remaining - len(MARKETS) < RESERVE:
            print(f"Stopping: only {remaining} credits remain (reserve {RESERVE})")
            break
        fetched_at = now if args.now else datetime.now(timezone.utc)
        try:
            data, headers = api_get(f"/sports/{SPORT}/events/{ev['id']}/odds", key, markets=",".join(MARKETS),
                                    bookmakers=",".join(BOOK_KEYS), oddsFormat="decimal", dateFormat="iso")
        except RuntimeError as e:
            print(f"WARNING: could not fetch {g['home']} v {g['away']}: {e}")
            errors += 1
            continue
        stamp = fetched_at.strftime("%Y%m%dT%H%M%SZ")
        (raw_dir / f"{ev['id']}_{stamp}.json").write_text(json.dumps(data), encoding="utf-8")
        last = _int(headers.get("x-requests-last"))
        credits += last if last is not None else len(MARKETS)
        if headers.get("x-requests-remaining"):
            remaining = _int(headers["x-requests-remaining"])

        prices = parse_event(data)
        if not any(prices.values()):
            print(f"WARNING: no prices yet for {g['home']} v {g['away']}; will retry next run")
            continue
        for book in BOOKS:
            tables.setdefault((book, g["season"]), []).append(
                make_row(g["season"], ev["id"], ts(ev["commence_time"]), g["home"], g["away"],
                         fetched_at, prices.get(book, {})))
            touched.add((book, g["season"]))
        fetched += 1
        if "odds_u45" not in prices.get("1xbet", {}):
            print(f"WARNING: 1xbet has no Under 4.5 for {g['home']} v {g['away']}")
        print(f"{g['home']} v {g['away']}: priced")

    for book, season in sorted(touched):
        write_table(odds_dir / book / f"{season}.csv", tables[(book, season)])

    usage = root / "enrichment" / "the_odds_api" / "usage.csv"
    new_file = not usage.exists()
    with open(usage, "a", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=USAGE_FIELDS, lineterminator="\n")
        if new_file:
            w.writeheader()
        w.writerow({"time": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "events_fetched": fetched,
                    "credits_this_run": credits, "credits_remaining": "" if remaining is None else remaining})
    print(f"{fetched} of {len(todo)} games priced, {credits} credits used, "
          f"{'?' if remaining is None else remaining} remaining")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())