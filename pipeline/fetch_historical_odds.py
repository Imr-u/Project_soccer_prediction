#!/usr/bin/env python3
"""
Collect pre-kickoff bookmaker odds for finished EPL matches from OddsPapi.

Design (agreed in chat):
  * One request per match returns 3 bookmakers: 1xbet (main), pinnacle, bet365.
  * Only match-level markets are kept (results, double chance, draw no bet,
    goals, team totals, handicaps, corners, bookings, cards, shots).
    Player markets are skipped entirely.
  * Only snapshots BEFORE kickoff are kept. Kickoff = the earlier of
    startTime and trueStartTime.
  * Per bookmaker x market x outcome we store a compact summary: first price,
    prices at 24h / 6h / 1h before kickoff, last price, min, max, count.
  * OddsPapi only keeps full history for recent matches, so we only request
    finished matches from the last --window-days days, newest first.
  * One gzipped CSV per match: enrichment/odds_api/odds/<fixture_id>.csv.gz
"""

import argparse
import csv
import gzip
import json
import os
import sys
import time

from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests


# ============================================================
# CONFIGURATION
# ============================================================

BASE_URL = "https://api.oddspapi.io/v4"

API_KEY = os.getenv("ODDSPAPI_API_KEY")

SOCCER_SPORT_ID = 10
TOURNAMENT_ID = 17            # English Premier League (confirmed from logs)

BOOKMAKERS = ["1xbet", "pinnacle", "bet365"]   # API allows at most 3

FINISHED_STATUS_ID = 2        # statusId seen on every finished fixture
FINISHED_BUFFER_HOURS = 3     # skip matches that kicked off < 3h ago
DEFAULT_WINDOW_DAYS = 60      # OddsPapi keeps full markets ~2 months
MAX_ATTEMPTS = 3              # give up on a fixture after 3 empty tries
MAX_CONSECUTIVE_404 = 5       # stop the run after this many 404s in a row

CHECKPOINT_HOURS = (24, 6, 1)

CATALOG_VERSION = 1           # bump when the whitelist below changes

OUTPUT_DIR = Path("enrichment/odds_api")
ODDS_DIR = OUTPUT_DIR / "odds"

FIXTURES_FILE = OUTPUT_DIR / "fixtures.csv"
STATUS_FILE = OUTPUT_DIR / "fixture_status.csv"
CATALOG_FILE = OUTPUT_DIR / "market_catalog_soccer.json"

COOLDOWNS = {
    "fixtures": 2.1,
    "markets": 1.1,
    "historical-odds": 5.1,
}

# Match-level market types worth keeping.
KEEP_MARKET_TYPES = {
    # results
    "1x2", "drawnobet", "doublechance",
    "spreads", "spreads-european",
    # goals
    "totals", "teamtotals-team1", "teamtotals-team2",
    "bothteamsscore",
    "cleansheet-team1", "cleansheet-team2",
    "toscore-team1", "toscore-team2",
    "wintonil-team1", "wintonil-team2",
    # corners
    "1x2-corners", "totals-corners",
    "teamtotals-corners-team1", "teamtotals-corners-team2",
    "spreads-corners",
    # bookings / cards
    "1x2-bookings", "totals-bookings",
    "teamtotals-bookings-team1", "teamtotals-bookings-team2",
    "spreads-bookings",
    "totals-yellow-cards",
    "teamtotals-yellow-cards-team1", "teamtotals-yellow-cards-team2",
    "totals-red-cards",
    "teamtotals-red-cards-team1", "teamtotals-red-cards-team2",
    # shots
    "totals-shots",
    "teamtotals-shots-team1", "teamtotals-shots-team2",
}

# fulltime, first half, second half. Excludes "result", "overtime", etc.
KEEP_PERIODS = {"fulltime", "p1", "p2"}

ODDS_FIELDS = [
    "fixture_id",
    "date",
    "kickoff_utc",
    "home_team",
    "away_team",
    "bookmaker",
    "market_id",
    "market_name",
    "market_type",
    "period",
    "handicap",
    "outcome_id",
    "outcome_name",
    "first_created_at",
    "hours_first_before_ko",
    "first_price",
    "price_24h_before",
    "price_6h_before",
    "price_1h_before",
    "last_created_at",
    "hours_last_before_ko",
    "last_price",
    "min_price",
    "max_price",
    "snapshot_count",
]

FIXTURE_FIELDS = [
    "fixture_id",
    "date",
    "kickoff_utc",
    "start_time",
    "home_team",
    "away_team",
    "status_id",
]

STATUS_FIELDS = [
    "fixture_id",
    "date",
    "home_team",
    "away_team",
    "status",
    "attempts",
    "row_count",
    "bookmakers_returned",
    "last_checked_utc",
    "error",
]

session = requests.Session()
last_request = {}


# ============================================================
# EXCEPTIONS
# ============================================================

class OddsPapiNotFound(Exception):
    """HTTP 404: no historical odds stored for this fixture."""


class OddsPapiRestricted(Exception):
    """HTTP 403 RESTRICTED_ACCESS: plan does not allow this request."""


# ============================================================
# HELPERS
# ============================================================

def scrub(text):
    """Remove the API key from any text that may be printed or saved."""
    text = str(text)

    if API_KEY:
        text = text.replace(API_KEY, "***")

    return text


def to_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def parse_datetime(value):

    if not value:
        return None

    try:
        value = str(value).replace("Z", "+00:00")
        result = datetime.fromisoformat(value)

        if result.tzinfo is None:
            result = result.replace(tzinfo=timezone.utc)

        return result.astimezone(timezone.utc)

    except (ValueError, TypeError):
        return None


def now_utc():
    return datetime.now(timezone.utc).isoformat()


def ensure_directories():
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    ODDS_DIR.mkdir(parents=True, exist_ok=True)


def load_json(path):

    if not path.exists():
        return None

    with open(path, encoding="utf-8") as file:
        return json.load(file)


def save_json(path, data):

    with open(path, "w", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False)


def load_csv(path):

    if not path.exists():
        return []

    with open(path, "r", newline="", encoding="utf-8") as file:
        return list(csv.DictReader(file))


def save_csv(path, rows, fields):

    with open(path, "w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(
            file,
            fieldnames=fields,
            extrasaction="ignore",
        )
        writer.writeheader()
        writer.writerows(rows)


def write_odds_file(fixture_id, rows):
    """Write one gzipped CSV per fixture (atomic replace)."""

    path = ODDS_DIR / f"{fixture_id}.csv.gz"
    tmp_path = ODDS_DIR / f"{fixture_id}.csv.gz.tmp"

    with gzip.open(tmp_path, "wt", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(
            file,
            fieldnames=ODDS_FIELDS,
            extrasaction="ignore",
        )
        writer.writeheader()
        writer.writerows(rows)

    os.replace(tmp_path, path)


# ============================================================
# API REQUESTS
# ============================================================

def api_get(endpoint, params=None):

    if not API_KEY:
        raise RuntimeError("Missing ODDSPAPI_API_KEY environment variable.")

    minimum_wait = COOLDOWNS.get(endpoint, 1.1)

    request_params = dict(params or {})
    request_params["apiKey"] = API_KEY

    url = f"{BASE_URL}/{endpoint}"

    last_error = None

    for attempt in range(3):

        elapsed = time.monotonic() - last_request.get(endpoint, 0)

        if elapsed < minimum_wait:
            time.sleep(minimum_wait - elapsed)

        try:
            response = session.get(
                url,
                params=request_params,
                timeout=120,
            )

        except requests.RequestException as error:
            last_error = scrub(error)
            last_request[endpoint] = time.monotonic()

            print(
                f"Network error on /{endpoint}: {last_error}. Retrying...",
                flush=True,
            )
            time.sleep(5)
            continue

        last_request[endpoint] = time.monotonic()

        if response.status_code == 404:
            raise OddsPapiNotFound(response.text[:500])

        if (
            response.status_code == 403
            and "RESTRICTED_ACCESS" in response.text
        ):
            raise OddsPapiRestricted(response.text[:500])

        if response.status_code == 429:

            try:
                error_data = response.json().get("error", {})
                retry_ms = error_data.get("retryMs", 5000)
            except (ValueError, AttributeError):
                retry_ms = 5000

            if attempt < 2:
                wait = max(float(retry_ms) / 1000, minimum_wait)
                print(f"Rate limited. Waiting {wait:.1f}s...", flush=True)
                time.sleep(wait)
                continue

        if not response.ok:
            raise RuntimeError(
                f"OddsPapi HTTP {response.status_code} "
                f"on /{endpoint}: {scrub(response.text[:800])}"
            )

        try:
            return response.json()

        except ValueError:
            raise RuntimeError(
                f"Invalid JSON from /{endpoint}: "
                f"{scrub(response.text[:500])}"
            )

    raise RuntimeError(
        f"Request failed after retries: /{endpoint} ({last_error})"
    )


# ============================================================
# MARKET CATALOGUE (soccer, whitelisted, cached)
# ============================================================

def build_catalog(raw):
    """Keep only whitelisted soccer match markets, slimmed down."""

    catalog = {}

    for market in raw:

        if market.get("sportId") != SOCCER_SPORT_ID:
            continue

        if market.get("playerProp"):
            continue

        market_type = str(market.get("marketType", "")).lower()
        period = str(market.get("period", "")).lower()

        if market_type not in KEEP_MARKET_TYPES:
            continue

        if period not in KEEP_PERIODS:
            continue

        outcomes = {}

        for outcome in market.get("outcomes", []):

            outcome_id = outcome.get("outcomeId")

            if outcome_id is None:
                continue

            outcomes[str(outcome_id)] = str(
                outcome.get("outcomeName", "")
            )

        catalog[str(market["marketId"])] = {
            "name": market.get("marketName", ""),
            "type": market_type,
            "period": period,
            "handicap": market.get("handicap"),
            "outcomes": outcomes,
        }

    return catalog


def load_catalog():

    cached = load_json(CATALOG_FILE)

    if (
        isinstance(cached, dict)
        and cached.get("version") == CATALOG_VERSION
        and cached.get("markets")
    ):
        print(
            f"Market catalogue (cached): {len(cached['markets'])} markets",
            flush=True,
        )
        return cached["markets"]

    raw = api_get("markets", {"language": "en"})

    if not isinstance(raw, list):
        raise RuntimeError("Unexpected /markets response (not a list).")

    markets = build_catalog(raw)

    if not markets:
        raise RuntimeError("Market whitelist matched nothing. Check filters.")

    save_json(
        CATALOG_FILE,
        {"version": CATALOG_VERSION, "markets": markets},
    )

    print(
        f"Market catalogue (fetched): {len(markets)} whitelisted soccer "
        f"markets out of {len(raw)} total",
        flush=True,
    )

    return markets


# ============================================================
# FIXTURES
# ============================================================

def get_fixtures():

    data = api_get(
        "fixtures",
        {"tournamentId": TOURNAMENT_ID, "language": "en"},
    )

    if not isinstance(data, list):
        raise RuntimeError(
            f"Unexpected fixtures response: {scrub(str(data)[:500])}"
        )

    fixtures = []

    for item in data:

        fixture_id = item.get("fixtureId")

        if not fixture_id:
            continue

        start = parse_datetime(item.get("startTime"))
        true_start = parse_datetime(item.get("trueStartTime"))

        times = [t for t in (start, true_start) if t is not None]

        if not times:
            continue

        # Earlier of the two = safest pre-kickoff cutoff.
        kickoff = min(times)

        fixtures.append({
            "fixture_id": str(fixture_id),
            "date": kickoff.date().isoformat(),
            "kickoff_utc": kickoff.isoformat(),
            "start_time": start.isoformat() if start else "",
            "home_team": item.get("participant1Name", ""),
            "away_team": item.get("participant2Name", ""),
            "status_id": item.get("statusId"),
            "kickoff_dt": kickoff,
        })

    if not fixtures:
        raise RuntimeError("No EPL fixtures returned.")

    save_csv(FIXTURES_FILE, fixtures, FIXTURE_FIELDS)

    print(f"Fixture registry: {len(fixtures)}", flush=True)

    return fixtures


# ============================================================
# EXTRACTION
# ============================================================

def extract_snapshots(player_data):

    if isinstance(player_data, list):
        return player_data

    if isinstance(player_data, dict):
        snapshots = player_data.get("snapshots")

        if isinstance(snapshots, list):
            return snapshots

    return []


def summarize_series(snapshots, kickoff):
    """Compress one price series into first / checkpoints / last / min / max."""

    points = []

    for snapshot in snapshots:

        created = parse_datetime(snapshot.get("createdAt"))

        # Pre-kickoff only.
        if created is None or created >= kickoff:
            continue

        # Ignore suspended prices.
        if snapshot.get("active") is False:
            continue

        try:
            price = float(snapshot.get("price"))
        except (TypeError, ValueError):
            continue

        points.append((created, price))

    if not points:
        return None

    points.sort(key=lambda point: point[0])

    first_time, first_price = points[0]
    last_time, last_price = points[-1]

    prices = [price for _, price in points]

    def hours_before(timestamp):
        return round((kickoff - timestamp).total_seconds() / 3600, 2)

    summary = {
        "first_created_at": first_time.isoformat(),
        "hours_first_before_ko": hours_before(first_time),
        "first_price": first_price,
        "last_created_at": last_time.isoformat(),
        "hours_last_before_ko": hours_before(last_time),
        "last_price": last_price,
        "min_price": min(prices),
        "max_price": max(prices),
        "snapshot_count": len(points),
    }

    # Price in effect at each checkpoint (blank if the series started later).
    for hours in CHECKPOINT_HOURS:

        limit = kickoff - timedelta(hours=hours)
        value = None

        for created, price in points:
            if created <= limit:
                value = price
            else:
                break

        summary[f"price_{hours}h_before"] = value

    return summary


def extract_rows(historical, fixture, catalog):

    kickoff = fixture["kickoff_dt"]

    bookmakers = historical.get("bookmakers") or {}

    rows = []
    returned = []

    for slug, bookmaker_data in bookmakers.items():

        markets = (bookmaker_data or {}).get("markets") or {}

        rows_before = len(rows)

        for market_id, market_data in markets.items():

            meta = catalog.get(str(market_id))

            if meta is None:
                continue

            outcomes = (market_data or {}).get("outcomes") or {}

            for outcome_id, outcome_data in outcomes.items():

                players = (outcome_data or {}).get("players") or {}

                # Match-level markets use player id "0".
                if "0" not in players:
                    continue

                summary = summarize_series(
                    extract_snapshots(players["0"]),
                    kickoff,
                )

                if summary is None:
                    continue

                row = {
                    "fixture_id": fixture["fixture_id"],
                    "date": fixture["date"],
                    "kickoff_utc": fixture["kickoff_utc"],
                    "home_team": fixture["home_team"],
                    "away_team": fixture["away_team"],
                    "bookmaker": slug,
                    "market_id": str(market_id),
                    "market_name": meta["name"],
                    "market_type": meta["type"],
                    "period": meta["period"],
                    "handicap": meta["handicap"],
                    "outcome_id": str(outcome_id),
                    "outcome_name": meta["outcomes"].get(
                        str(outcome_id), ""
                    ),
                }

                row.update(summary)
                rows.append(row)

        if len(rows) > rows_before:
            returned.append(slug)

    return rows, returned


# ============================================================
# STATUS TRACKING
# ============================================================

def is_done(fixture_id, status_rows):

    row = status_rows.get(fixture_id)

    if not row:
        return False

    odds_file = ODDS_DIR / f"{fixture_id}.csv.gz"

    if row.get("status") == "COMPLETE" and odds_file.exists():
        return True

    return to_int(row.get("attempts")) >= MAX_ATTEMPTS


def make_status(fixture, status, attempts, row_count, returned, error):

    return {
        "fixture_id": fixture["fixture_id"],
        "date": fixture["date"],
        "home_team": fixture["home_team"],
        "away_team": fixture["away_team"],
        "status": status,
        "attempts": attempts,
        "row_count": row_count,
        "bookmakers_returned": "|".join(returned),
        "last_checked_utc": now_utc(),
        "error": scrub(error)[:500],
    }


def save_status(status_rows):
    save_csv(STATUS_FILE, list(status_rows.values()), STATUS_FIELDS)


# ============================================================
# MAIN
# ============================================================

def main():

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--max-requests",
        type=int,
        default=80,
        help="Maximum historical-odds requests this run.",
    )

    parser.add_argument(
        "--window-days",
        type=int,
        default=DEFAULT_WINDOW_DAYS,
        help="Only fetch matches that kicked off within this many days.",
    )

    parser.add_argument(
        "--list-only",
        action="store_true",
        help="Show which matches would be fetched, then exit.",
    )

    args = parser.parse_args()

    if args.max_requests < 1:
        raise ValueError("--max-requests must be at least 1.")

    if not API_KEY:
        raise RuntimeError("Missing ODDSPAPI_API_KEY GitHub secret.")

    ensure_directories()

    catalog = load_catalog()
    fixtures = get_fixtures()

    status_rows = {
        row["fixture_id"]: row
        for row in load_csv(STATUS_FILE)
        if row.get("fixture_id")
    }

    now = datetime.now(timezone.utc)

    oldest = now - timedelta(days=args.window_days)
    newest = now - timedelta(hours=FINISHED_BUFFER_HOURS)

    in_window = [
        fixture
        for fixture in fixtures
        if fixture["status_id"] == FINISHED_STATUS_ID
        and oldest <= fixture["kickoff_dt"] <= newest
    ]

    queue = [
        fixture
        for fixture in in_window
        if not is_done(fixture["fixture_id"], status_rows)
    ]

    # Newest first: recent matches are the ones OddsPapi still has.
    queue.sort(key=lambda fixture: fixture["kickoff_dt"], reverse=True)

    print(
        f"Finished matches in last {args.window_days} days: "
        f"{len(in_window)} | already done: {len(in_window) - len(queue)} "
        f"| to fetch: {len(queue)}",
        flush=True,
    )

    if args.list_only:

        for fixture in queue[:20]:
            print(
                f"  {fixture['date']} | {fixture['home_team']} vs "
                f"{fixture['away_team']} | {fixture['fixture_id']}"
            )

        return 0

    requests_used = 0
    consecutive_404 = 0

    fixtures_complete = 0
    fixtures_empty = 0
    fixtures_not_found = 0
    fixtures_failed = 0
    rows_written = 0

    abort_reason = ""
    exit_code = 0

    for fixture in queue:

        fixture_id = fixture["fixture_id"]

        if requests_used >= args.max_requests:
            print("\nHistorical request limit reached.", flush=True)
            break

        previous = status_rows.get(fixture_id, {})
        attempts = to_int(previous.get("attempts")) + 1

        print(
            f"\nFetching {fixture['home_team']} vs {fixture['away_team']} "
            f"| {fixture['date']} | {fixture_id}",
            flush=True,
        )

        # Failed requests count against the budget too.
        requests_used += 1

        try:
            historical = api_get(
                "historical-odds",
                {
                    "fixtureId": fixture_id,
                    "bookmakers": ",".join(BOOKMAKERS),
                },
            )

            consecutive_404 = 0

            rows, returned = extract_rows(historical, fixture, catalog)

            if rows:
                write_odds_file(fixture_id, rows)

                status_rows[fixture_id] = make_status(
                    fixture, "COMPLETE", attempts, len(rows), returned, "",
                )

                fixtures_complete += 1
                rows_written += len(rows)

                print(
                    f"COMPLETE | rows: {len(rows)} "
                    f"| bookmakers: {', '.join(returned)}",
                    flush=True,
                )

            else:
                status_rows[fixture_id] = make_status(
                    fixture, "NO_TARGET_MARKETS", attempts, 0, [], "",
                )

                fixtures_empty += 1

                print(
                    "Response had no whitelisted pre-kickoff prices.",
                    flush=True,
                )

        except OddsPapiNotFound as error:

            consecutive_404 += 1

            status_rows[fixture_id] = make_status(
                fixture, "NOT_FOUND", attempts, 0, [], str(error),
            )

            fixtures_not_found += 1

            print(f"404: {scrub(error)}", flush=True)

        except OddsPapiRestricted as error:

            # Plan restriction: stop now, do not burn more requests.
            abort_reason = f"403 RESTRICTED_ACCESS: {scrub(error)}"
            exit_code = 1

            print(f"\nSTOPPED: {abort_reason}", flush=True)
            break

        except Exception as error:

            status_rows[fixture_id] = make_status(
                fixture, "REQUEST_ERROR", attempts, 0, [], str(error),
            )

            fixtures_failed += 1

            print(f"Request failed: {scrub(error)}", flush=True)

        save_status(status_rows)

        print(
            f"Progress: {requests_used}/{args.max_requests} requests used",
            flush=True,
        )

        if consecutive_404 >= MAX_CONSECUTIVE_404:
            abort_reason = (
                f"{consecutive_404} consecutive 404s "
                "(older matches have probably expired)"
            )
            print(f"\nSTOPPED: {abort_reason}", flush=True)
            break

    save_status(status_rows)

    odds_files = len(list(ODDS_DIR.glob("*.csv.gz")))

    print("\n======================================")
    print("HISTORICAL ODDS SUMMARY")
    print("======================================")
    print(f"Requests attempted: {requests_used}")
    print(f"Request limit: {args.max_requests}")
    print(f"Matches completed: {fixtures_complete}")
    print(f"Matches with no usable prices: {fixtures_empty}")
    print(f"Matches not found (404): {fixtures_not_found}")
    print(f"Matches with errors: {fixtures_failed}")
    print(f"Rows written this run: {rows_written}")
    print(f"Match files in repo: {odds_files}")

    if abort_reason:
        print(f"Run stopped early: {abort_reason}")

    print("======================================")

    return exit_code


# ============================================================
# ENTRY POINT
# ============================================================

if __name__ == "__main__":

    try:
        sys.exit(main())

    except Exception as error:

        print(f"\nFATAL ERROR: {scrub(error)}", flush=True)

        sys.exit(1)