"""Fetch pre-match odds for the current and upcoming games from The Odds API (v4).

This is the live odds source. OddsPapi is archive-only and nothing here depends on it.

Which games: the games in data/fixtures.csv (football-data's upcoming round) that have not kicked off.
  new game       no row in the odds tables yet: all three markets are fetched and stored.
  known game     a price we use is still blank (1xbet 12, 1xbet Under 4.5, Pinnacle Under 11.0): only the MISSING
                 markets are fetched again, at most once every RETRY_EVERY (4 hours) per game, and only
                 until kickoff (MIN_LEAD before it). Once all three prices are in, the game is never fetched again.
A price that is already filled is NEVER changed. A retry only fills blank cells. Re-running costs no credits when
there is nothing new and nothing due.

Output: one row per match per bookmaker in alpha_source/odds/<bookmaker>/<season>.csv, columns
    season, event_id, kickoff, home, away, fetched_at, odds_12, odds_u45, odds_o45, odds_u11, odds_o11,
    corners_line, filled_at, retried_at
  fetched_at   first fetch of the game
  filled_at    last time a blank cell was filled by a retry (blank if never)
  retried_at   last time the game was requested (starts as fetched_at); the 4 hour cooldown counts from here
  odds_12   double chance "home or away" (no draw)
  odds_u45 / odds_o45   Under / Over 4.5 goals
  odds_u11 / odds_o11   Under / Over 11.0 corners (an Asian line: exactly 11 refunds the stake)
  corners_line          11.0 when the corners prices are present
A blank means the bookmaker did not offer it (yet). Team names are stored in football-data's spelling (teams.py).
Bookmakers: onexbet (saved as 1xbet) and pinnacle. In the data checked by hand, 1xbet had 12 and Under 4.5 but
no corners market; Pinnacle had corners but no 4.5 goals line. Retries only chase the three prices we use.
Tables written before filled_at/retried_at existed are read as they are and get the two columns on the next write.

Credits: each market on one game costs 1 credit (3 markets = 3 credits per new game, about 30 per round; a retry
costs 1 credit per missing market). The run stops at --max-credits and whenever fewer than RESERVE credits remain.
Raw responses are saved in enrichment/the_odds_api/raw/ so the tables can be rebuilt for free with --reparse
(first response creates the row, later responses only fill blanks), and every run is logged in
enrichment/the_odds_api/usage.csv (events_fetched = games requested, new and retried).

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
OLD_COLUMNS = ["season", "event_id", "kickoff", "home", "away", "fetched_at"] + PRICE_COLUMNS + ["corners_line"]
COLUMNS = OLD_COLUMNS + ["filled_at", "retried_at"]
WANTED = {"1xbet": ["odds_12", "odds_u45"], "pinnacle": ["odds_u11"]}      # the prices the site uses
COLUMN_MARKET = {"odds_12": "double_chance", "odds_u45": "alternate_totals", "odds_u11": "alternate_totals_corners"}
USAGE_FIELDS = ["time", "events_fetched", "credits_this_run", "credits_remaining"]
TS = "%Y-%m-%dT%H:%M:%SZ"
RAW_TS = "%Y%m%dT%H%M%SZ"
MIN_LEAD = timedelta(minutes=10)                               # do not fetch games that are about to start
RETRY_EVERY = timedelta(hours=4)                               # at most one retry per game in this time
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
    row.update(season=season, event_id=event_id, kickoff=kickoff.strftime(TS),
               home=home, away=away, fetched_at=fetched_at.strftime(TS), retried_at=fetched_at.strftime(TS))
    row.update({k: v for k, v in prices.items() if k in PRICE_COLUMNS})
    if "odds_u11" in prices:
        row["corners_line"] = CORNERS_LINE
    return row


def fill_row(row, prices, when):
    """Fill the BLANK price cells of a stored row from a newer response. Filled cells are never touched.

    Always records the request time in retried_at. Returns the columns that were filled.
    """
    stamp = when.strftime(TS)
    row["retried_at"] = stamp
    filled = [c for c in PRICE_COLUMNS if str(row.get(c, "")) == "" and c in prices]
    for c in filled:
        row[c] = prices[c]
    if filled:
        row["filled_at"] = stamp
        if str(row.get("odds_u11", "")) != "" and str(row.get("corners_line", "")) == "":
            row["corners_line"] = CORNERS_LINE
    return filled


# ---------- tables ----------

def read_table(path):
    if not Path(path).exists():
        return []
    with open(path, encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames == COLUMNS:
            return list(reader)
        if reader.fieldnames == OLD_COLUMNS:                      # written before retries existed
            rows = list(reader)
            for r in rows:
                r["filled_at"], r["retried_at"] = "", r["fetched_at"]
            return rows
        sys.exit(f"ERROR: {path} does not have the odds-table columns. If it holds the old OddsPapi backfill, "
                 "move it first: git mv alpha_source/odds enrichment/odds_api/backfill")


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


def index_rows(tables):
    """{(season, home, away): {bookmaker: row}} over all stored rows (the same row objects, so edits stick)."""
    by_game = {}
    for (book, _), rows in tables.items():
        for r in rows:
            by_game.setdefault((r["season"], r["home"], r["away"]), {})[book] = r
    return by_game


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


def missing_markets(rows_by_book):
    """The API markets still needed: those behind a blank price we use. Never-offered extras are not chased."""
    need = []
    for book, cols in WANTED.items():
        row = rows_by_book.get(book)
        if row is None:
            continue
        for c in cols:
            if str(row.get(c, "")) == "" and COLUMN_MARKET[c] not in need:
                need.append(COLUMN_MARKET[c])
    return need


def plan(games, by_game, now):
    """What to request: new games (all markets) first, then due retries (missing markets), soonest kickoff first.

    A retry is due when a wanted price is blank and the game was last requested at least RETRY_EVERY ago.
    """
    jobs = []
    for g in games:
        have = by_game.get((g["season"], g["home"], g["away"]))
        if have is None:
            jobs.append({"game": g, "markets": list(MARKETS), "event_id": None})
            continue
        need = missing_markets(have)
        last = max(ts(r.get("retried_at") or r["fetched_at"]) for r in have.values())
        if need and now - last >= RETRY_EVERY:
            jobs.append({"game": g, "markets": need, "event_id": next(iter(have.values()))["event_id"]})
    jobs.sort(key=lambda j: (j["event_id"] is not None, j["game"]["kickoff"]))
    return jobs


def reparse(root, odds_dir):
    """Rebuild table rows from the saved raw responses (0 credits).

    Per game the earliest response with prices creates the row; every later response only fills blank cells,
    exactly as the live retries did.
    """
    raw_dir = root / "enrichment" / "the_odds_api" / "raw"
    by_event = {}
    for p in sorted(raw_dir.glob("*.json")):
        eid, stamp = p.stem.rsplit("_", 1)
        by_event.setdefault(eid, []).append((stamp, p))
    tables = load_tables(odds_dir)
    rebuilt = 0
    for eid, files in by_event.items():
        built, season = {}, None
        for stamp, p in sorted(files):
            data = json.loads(p.read_text(encoding="utf-8"))
            prices = parse_event(data)
            when = datetime.strptime(stamp, RAW_TS).replace(tzinfo=timezone.utc)
            if not built:
                if not any(prices.values()):
                    continue
                home, away = canon(data["home_team"], "the-odds-api"), canon(data["away_team"], "the-odds-api")
                kickoff = ts(data["commence_time"])
                season = season_of(kickoff.astimezone(LONDON).date())
                built = {book: make_row(season, eid, kickoff, home, away, when, prices.get(book, {}))
                         for book in BOOKS}
            else:
                for book in BOOKS:
                    fill_row(built[book], prices.get(book, {}), when)
        if not built:
            continue
        for book in BOOKS:
            rows = tables.setdefault((book, season), [])
            rows[:] = [r for r in rows if r["event_id"] != eid]
            rows.append(built[book])
        rebuilt += 1
    for (book, season), rows in tables.items():
        write_table(odds_dir / book / f"{season}.csv", rows)
    print(f"Rebuilt {rebuilt} games from {len(by_event)} saved games' responses")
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
    jobs = plan(upcoming_games(root / "data" / "fixtures.csv", now), index_rows(tables), now)
    if not jobs:
        print("No new games to price and no blank prices due for a retry")
        return 0

    events, headers = api_get(f"/sports/{SPORT}/events", key, dateFormat="iso")        # costs 0 credits
    remaining = _int(headers.get("x-requests-remaining"))
    index = {}
    for ev in events:                           # an unknown team name raises UnknownTeam and fails the run
        index[(canon(ev["home_team"], "the-odds-api"), canon(ev["away_team"], "the-odds-api"))] = ev

    raw_dir = root / "enrichment" / "the_odds_api" / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    credits, fetched, retried, filled_games, errors, touched = 0, 0, 0, 0, 0, set()
    n_new = sum(1 for j in jobs if j["event_id"] is None)
    for job in jobs:
        g, markets, is_new = job["game"], job["markets"], job["event_id"] is None
        ev = index.get((g["home"], g["away"])) if is_new else {"id": job["event_id"]}
        if ev is None or (is_new and abs(ts(ev["commence_time"]) - g["kickoff"]) > timedelta(days=1)):
            print(f"WARNING: no Odds API event for {g['home']} v {g['away']}; will retry next run")
            continue
        if credits + len(markets) > args.max_credits:
            print(f"Stopping: --max-credits {args.max_credits} reached")
            break
        if remaining is not None and remaining - len(markets) < RESERVE:
            print(f"Stopping: only {remaining} credits remain (reserve {RESERVE})")
            break
        fetched_at = now if args.now else datetime.now(timezone.utc)
        try:
            data, headers = api_get(f"/sports/{SPORT}/events/{ev['id']}/odds", key, markets=",".join(markets),
                                    bookmakers=",".join(BOOK_KEYS), oddsFormat="decimal", dateFormat="iso")
        except RuntimeError as e:
            print(f"WARNING: could not fetch {g['home']} v {g['away']}: {e}")
            errors += 1
            continue
        stamp = fetched_at.strftime(RAW_TS)
        (raw_dir / f"{ev['id']}_{stamp}.json").write_text(json.dumps(data), encoding="utf-8")
        last = _int(headers.get("x-requests-last"))
        credits += last if last is not None else len(markets)
        if headers.get("x-requests-remaining"):
            remaining = _int(headers["x-requests-remaining"])

        prices = parse_event(data)
        if is_new:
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
        else:
            have = index_rows(tables)[(g["season"], g["home"], g["away"])]
            filled = []
            for book, row in have.items():
                filled += [f"{book}:{c}" for c in fill_row(row, prices.get(book, {}), fetched_at)]
                touched.add((book, g["season"]))
            retried += 1
            filled_games += bool(filled)
            print(f"{g['home']} v {g['away']}: retry filled {', '.join(filled) if filled else 'nothing'}")

    for book, season in sorted(touched):
        write_table(odds_dir / book / f"{season}.csv", tables[(book, season)])

    usage = root / "enrichment" / "the_odds_api" / "usage.csv"
    new_file = not usage.exists()
    with open(usage, "a", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=USAGE_FIELDS, lineterminator="\n")
        if new_file:
            w.writeheader()
        w.writerow({"time": now.strftime(TS), "events_fetched": fetched + retried,
                    "credits_this_run": credits, "credits_remaining": "" if remaining is None else remaining})
    print(f"{fetched} of {n_new} games priced, {filled_games} of {retried} retries filled something, "
          f"{credits} credits used, {'?' if remaining is None else remaining} remaining")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())