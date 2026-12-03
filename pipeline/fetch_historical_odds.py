
#!/usr/bin/env python3

import argparse
import csv
import json
import os
import sys
import time

from datetime import datetime, timezone
from pathlib import Path

import requests


# ============================================================
# CONFIGURATION
# ============================================================

BASE_URL = "https://api.oddspapi.io/v4"

API_KEY = os.getenv("ODDSPAPI_API_KEY")

SPORT_ID = 10
BOOKMAKER = "1xbet"

TARGET_MARKET_TYPE = "totals-corners"
TARGET_PERIOD = "fulltime"
TARGET_HANDICAP = 11.5

OUTPUT_DIR = Path("enrichment/odds_api")

FIXTURES_FILE = OUTPUT_DIR / "fixtures.csv"
MARKET_FILE = OUTPUT_DIR / "market_catalog.json"
HISTORICAL_FILE = OUTPUT_DIR / "historical_odds.csv"
STATUS_FILE = OUTPUT_DIR / "fixture_status.csv"

COOLDOWNS = {
    "tournaments": 1.1,
    "fixtures": 2.1,
    "markets": 1.1,
    "historical-odds": 5.1,
}

session = requests.Session()
last_request = {}


# ============================================================
# CUSTOM EXCEPTIONS
# ============================================================

class OddsPapiNotFound(Exception):
    """OddsPapi returned HTTP 404: no historical data found."""


# ============================================================
# API REQUEST HANDLING
# ============================================================

def api_get(endpoint, params=None):

    if not API_KEY:
        raise RuntimeError(
            "Missing ODDSPAPI_API_KEY environment variable."
        )

    minimum_wait = COOLDOWNS.get(endpoint, 1.1)

    elapsed = time.monotonic() - last_request.get(endpoint, 0)

    if elapsed < minimum_wait:
        time.sleep(minimum_wait - elapsed)

    request_params = dict(params or {})
    request_params["apiKey"] = API_KEY

    url = f"{BASE_URL}/{endpoint}"

    for attempt in range(3):

        response = session.get(
            url,
            params=request_params,
            timeout=120,
        )

        last_request[endpoint] = time.monotonic()

        if response.status_code == 404:
            raise OddsPapiNotFound(
                response.text[:1000]
            )

        if response.status_code == 429:

            try:
                error_data = response.json().get("error", {})
                retry_ms = error_data.get("retryMs", 5000)
            except (ValueError, AttributeError):
                retry_ms = 5000

            if attempt < 2:
                wait = max(
                    float(retry_ms) / 1000,
                    minimum_wait,
                )

                print(f"Rate limited. Waiting {wait:.1f}s...")
                time.sleep(wait)
                continue

        if not response.ok:
            raise RuntimeError(
                f"OddsPapi HTTP {response.status_code} "
                f"on /{endpoint}: {response.text[:1500]}"
            )

        try:
            return response.json()

        except ValueError:
            raise RuntimeError(
                f"Invalid JSON response from /{endpoint}: "
                f"{response.text[:1000]}"
            )

    raise RuntimeError(
        f"Request failed after retries: /{endpoint}"
    )


# ============================================================
# FILE UTILITIES
# ============================================================

def ensure_directory():
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)


def load_json(path):

    if not path.exists():
        return None

    with open(path, encoding="utf-8") as file:
        return json.load(file)


def save_json(path, data):

    with open(path, "w", encoding="utf-8") as file:
        json.dump(
            data,
            file,
            indent=2,
            ensure_ascii=False,
        )


def load_csv(path):

    if not path.exists():
        return []

    with open(
        path,
        "r",
        newline="",
        encoding="utf-8",
    ) as file:
        return list(csv.DictReader(file))


def save_csv(path, rows, fields):

    with open(
        path,
        "w",
        newline="",
        encoding="utf-8",
    ) as file:

        writer = csv.DictWriter(
            file,
            fieldnames=fields,
            extrasaction="ignore",
        )

        writer.writeheader()
        writer.writerows(rows)


def parse_datetime(value):

    if not value:
        return None

    try:
        value = str(value).replace("Z", "+00:00")

        result = datetime.fromisoformat(value)

        if result.tzinfo is None:
            result = result.replace(
                tzinfo=timezone.utc
            )

        return result.astimezone(timezone.utc)

    except (ValueError, TypeError):
        return None


def now_utc():
    return datetime.now(timezone.utc).isoformat()


# ============================================================
# EPL TOURNAMENT
# ============================================================

def get_epl_tournament():

    data = api_get(
        "tournaments",
        {
            "sportId": SPORT_ID,
            "language": "en",
        },
    )

    if not isinstance(data, list):
        raise RuntimeError(
            f"Unexpected tournaments response: {str(data)[:1000]}"
        )

    matches = [
        item
        for item in data
        if str(
            item.get("tournamentName", "")
        ).lower() == "premier league"
        and str(
            item.get("categoryName", "")
        ).lower() == "england"
    ]

    if len(matches) != 1:
        raise RuntimeError(
            f"Expected one English Premier League tournament. "
            f"Found {len(matches)}."
        )

    tournament = matches[0]

    tournament_id = int(
        tournament["tournamentId"]
    )

    print(
        f"EPL identified: Premier League ID={tournament_id}"
    )

    return tournament_id


# ============================================================
# FIXTURE REGISTRY
# ============================================================

def get_fixtures(tournament_id):

    data = api_get(
        "fixtures",
        {
            "tournamentId": tournament_id,
            "language": "en",
        },
    )

    if not isinstance(data, list):
        raise RuntimeError(
            f"Unexpected fixtures response: {str(data)[:1000]}"
        )

    fixtures = []

    for item in data:

        fixture_id = item.get("fixtureId")

        if not fixture_id:
            continue

        kickoff = parse_datetime(
            item.get("trueStartTime")
            or item.get("startTime")
        )

        fixtures.append({
            "fixture_id": str(fixture_id),

            "date": (
                kickoff.date().isoformat()
                if kickoff else ""
            ),

            "kickoff_utc": (
                kickoff.isoformat()
                if kickoff else ""
            ),

            "home_team": item.get(
                "participant1Name", ""
            ),

            "away_team": item.get(
                "participant2Name", ""
            ),
        })

    if not fixtures:
        raise RuntimeError(
            "No EPL fixtures returned."
        )

    save_csv(
        FIXTURES_FILE,
        fixtures,
        [
            "fixture_id",
            "date",
            "kickoff_utc",
            "home_team",
            "away_team",
        ],
    )

    print(f"Fixture registry: {len(fixtures)}")

    return fixtures


# ============================================================
# MARKET CATALOGUE
# ============================================================

def get_markets():

    data = load_json(MARKET_FILE)

    if data is None:

        data = api_get(
            "markets",
            {
                "language": "en",
            },
        )

        save_json(MARKET_FILE, data)

    if not isinstance(data, list):
        raise RuntimeError(
            "Market catalogue is not a list. "
            "Inspect market_catalog.json."
        )

    return data


def identify_target_market(markets):

    candidates = []

    for market in markets:

        market_type = str(
            market.get("marketType", "")
        ).lower()

        period = str(
            market.get("period", "")
        ).lower()

        try:
            handicap = float(
                market.get("handicap")
            )
        except (TypeError, ValueError):
            continue

        if market_type != TARGET_MARKET_TYPE:
            continue

        if period != TARGET_PERIOD:
            continue

        if handicap != TARGET_HANDICAP:
            continue

        outcomes = market.get("outcomes", [])

        under = next(
            (
                outcome
                for outcome in outcomes
                if str(
                    outcome.get("outcomeName", "")
                ).lower() == "under"
            ),
            None,
        )

        if under:
            candidates.append(
                (market, under)
            )

    if len(candidates) != 1:

        raise RuntimeError(
            "Could not uniquely identify full-time "
            f"Under 11.5 corners market. "
            f"Found {len(candidates)} matches."
        )

    market, under = candidates[0]

    print(
        f"Target market: {market['marketName']} "
        f"| Market ID: {market['marketId']} "
        f"| Under outcome ID: {under['outcomeId']}"
    )

    return (
        str(market["marketId"]),
        str(under["outcomeId"]),
    )


# ============================================================
# HISTORICAL SNAPSHOT EXTRACTION
# ============================================================

def extract_player_snapshots(player_data):

    if isinstance(player_data, list):
        return player_data

    if isinstance(player_data, dict):

        snapshots = player_data.get("snapshots")

        if isinstance(snapshots, list):
            return snapshots

    return []


def extract_historical(
    historical,
    fixture,
    market_id,
    outcome_id,
):

    bookmakers = historical.get(
        "bookmakers", {}
    )

    bookmaker_data = bookmakers.get(
        BOOKMAKER
    )

    if not bookmaker_data:
        return [], "BOOKMAKER_NOT_FOUND"

    markets = bookmaker_data.get(
        "markets", {}
    )

    market_data = markets.get(
        market_id
    )

    if not market_data:
        return [], "TARGET_MARKET_NOT_FOUND"

    outcomes = market_data.get(
        "outcomes", {}
    )

    outcome_data = outcomes.get(
        outcome_id
    )

    if not outcome_data:
        return [], "UNDER_OUTCOME_NOT_FOUND"

    kickoff = parse_datetime(
        fixture["kickoff_utc"]
    )

    players = outcome_data.get(
        "players", {}
    )

    rows = []

    for player_id, player_data in players.items():

        snapshots = extract_player_snapshots(
            player_data
        )

        for snapshot in snapshots:

            created_at = parse_datetime(
                snapshot.get("createdAt")
            )

            if created_at is None:
                continue

            # Only retain snapshots before kickoff.
            if kickoff and created_at >= kickoff:
                continue

            rows.append({

                "fixture_id": fixture["fixture_id"],
                "date": fixture["date"],

                "home_team": fixture["home_team"],
                "away_team": fixture["away_team"],

                "bookmaker": BOOKMAKER,

                "market_id": market_id,
                "outcome_id": outcome_id,
                "outcome": "Under",

                "player_id": str(player_id),

                "created_at": created_at.isoformat(),

                "price": snapshot.get("price"),
                "limit": snapshot.get("limit"),
                "active": snapshot.get("active"),

                "exchange_meta": json.dumps(
                    snapshot.get("exchangeMeta"),
                    ensure_ascii=False,
                ),
            })

    if rows:
        return rows, "COMPLETE"

    return [], "NO_PREMATCH_SNAPSHOTS"


# ============================================================
# CSV SCHEMAS
# ============================================================

ODDS_FIELDS = [
    "fixture_id",
    "date",
    "home_team",
    "away_team",
    "bookmaker",
    "market_id",
    "outcome_id",
    "outcome",
    "player_id",
    "created_at",
    "price",
    "limit",
    "active",
    "exchange_meta",
]

STATUS_FIELDS = [
    "fixture_id",
    "date",
    "home_team",
    "away_team",
    "status",
    "snapshot_count",
    "last_checked_utc",
    "error",
]


# ============================================================
# SAVE PROGRESS
# ============================================================

def save_progress(odds_rows, status_rows):

    save_csv(
        HISTORICAL_FILE,
        odds_rows,
        ODDS_FIELDS,
    )

    save_csv(
        STATUS_FILE,
        list(status_rows.values()),
        STATUS_FIELDS,
    )


# ============================================================
# MAIN SCRAPER
# ============================================================

def main():

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--max-requests",
        type=int,
        default=80,
    )

    args = parser.parse_args()

    if args.max_requests < 1:
        raise ValueError(
            "--max-requests must be at least 1."
        )

    ensure_directory()

    if not API_KEY:
        raise RuntimeError(
            "Missing ODDSPAPI_API_KEY GitHub secret."
        )

    # 1. EPL tournament.
    tournament_id = get_epl_tournament()

    # 2. EPL fixtures.
    fixtures = get_fixtures(
        tournament_id
    )

    # 3. Target market.
    markets = get_markets()

    market_id, under_outcome_id = identify_target_market(
        markets
    )

    # 4. Load existing records.
    odds_rows = load_csv(
        HISTORICAL_FILE
    )

    old_status = load_csv(
        STATUS_FILE
    )

    status_rows = {
        row["fixture_id"]: row
        for row in old_status
    }

    # Skip fixtures already completed or confirmed
    # to have no historical odds.
    terminal_statuses = {
        "COMPLETE",
        "NO_HISTORICAL_DATA",
    }

    completed_ids = {
        fixture_id
        for fixture_id, row in status_rows.items()
        if row.get("status") in terminal_statuses
    }

    # Avoid duplicate snapshot records.
    existing_keys = {
        (
            row["fixture_id"],
            row["outcome_id"],
            row["player_id"],
            row["created_at"],
        )
        for row in odds_rows
    }

    requests_used = 0

    fixtures_skipped = 0
    fixtures_without_data = 0
    fixtures_completed = 0
    fixtures_failed = 0

    # 5. Historical requests.
    for fixture in fixtures:

        fixture_id = fixture["fixture_id"]

        if fixture_id in completed_ids:

            fixtures_skipped += 1
            continue

        # Check limit BEFORE attempting another request.
        if requests_used >= args.max_requests:

            print(
                "\nHistorical request limit reached."
            )

            break

        print(
            f"\nFetching "
            f"{fixture['home_team']} vs "
            f"{fixture['away_team']} "
            f"| {fixture['date']} "
            f"| {fixture_id}"
        )

        # IMPORTANT:
        # Increment before calling the API.
        # Failed requests count too.
        requests_used += 1

        try:

            historical = api_get(
                "historical-odds",
                {
                    "fixtureId": fixture_id,
                    "bookmakers": BOOKMAKER,
                },
            )

            new_rows, status = extract_historical(
                historical,
                fixture,
                market_id,
                under_outcome_id,
            )

            added = 0

            for row in new_rows:

                key = (
                    row["fixture_id"],
                    row["outcome_id"],
                    row["player_id"],
                    row["created_at"],
                )

                if key not in existing_keys:

                    odds_rows.append(row)
                    existing_keys.add(key)

                    added += 1

            status_rows[fixture_id] = {

                "fixture_id": fixture_id,
                "date": fixture["date"],

                "home_team": fixture["home_team"],
                "away_team": fixture["away_team"],

                "status": status,
                "snapshot_count": len(new_rows),

                "last_checked_utc": now_utc(),
                "error": "",
            }

            if status == "COMPLETE":
                fixtures_completed += 1

            else:
                fixtures_without_data += 1

            print(
                f"Status: {status} "
                f"| Retrieved: {len(new_rows)} "
                f"| Newly saved: {added}"
            )

        except OddsPapiNotFound as error:

            # 404 means OddsPapi has no historical
            # odds for this fixture/filter combination.
            status_rows[fixture_id] = {

                "fixture_id": fixture_id,
                "date": fixture["date"],

                "home_team": fixture["home_team"],
                "away_team": fixture["away_team"],

                "status": "NO_HISTORICAL_DATA",
                "snapshot_count": 0,

                "last_checked_utc": now_utc(),
                "error": str(error),
            }

            fixtures_without_data += 1

            print(
                "No historical odds available. "
                "Skipping this fixture."
            )

        except Exception as error:

            status_rows[fixture_id] = {

                "fixture_id": fixture_id,
                "date": fixture["date"],

                "home_team": fixture["home_team"],
                "away_team": fixture["away_team"],

                "status": "REQUEST_ERROR",
                "snapshot_count": 0,

                "last_checked_utc": now_utc(),
                "error": str(error),
            }

            fixtures_failed += 1

            print(
                f"Request failed: {error}"
            )

        # Save after EVERY fixture, including errors.
        save_progress(
            odds_rows,
            status_rows,
        )

        print(
            f"Progress: {requests_used}/"
            f"{args.max_requests} requests used"
        )

    # ========================================================
    # SUMMARY
    # ========================================================

    print("\n======================================")
    print("HISTORICAL ODDS SCRAPER SUMMARY")
    print("======================================")

    print(f"EPL fixtures found: {len(fixtures)}")

    print(f"Requests attempted: {requests_used}")
    print(f"Request limit: {args.max_requests}")

    print(f"Fixtures skipped: {fixtures_skipped}")
    print(f"Fixtures completed: {fixtures_completed}")

    print(f"Fixtures without data: {fixtures_without_data}")
    print(f"Fixtures with errors: {fixtures_failed}")

    print(f"Total snapshots stored: {len(odds_rows)}")

    print(f"Output directory: {OUTPUT_DIR}")

    print("======================================")


# ============================================================
# ENTRY POINT
# ============================================================

if __name__ == "__main__":

    try:
        main()

    except Exception as error:

        print(f"\nFATAL ERROR: {error}")

        sys.exit(1)
