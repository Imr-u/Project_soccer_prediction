
#!/usr/bin/env python3

import argparse
import csv
import json
import os
import sys
import time
from pathlib import Path
from datetime import datetime, timezone

import requests


# ============================================================
# CONFIGURATION
# ============================================================

BASE_URL = "https://api.oddspapi.io/v4"

API_KEY = os.getenv("ODDSPAPI_API_KEY")

BOOKMAKER = "1xbet"

TARGET_HANDICAP = 11.5
TARGET_PERIOD = "fulltime"
TARGET_MARKET_TYPE = "totals-corners"

OUTPUT_DIR = Path("enrichment/odds_api")

FIXTURES_FILE = OUTPUT_DIR / "fixtures.csv"
HISTORICAL_FILE = OUTPUT_DIR / "historical_odds.csv"
STATUS_FILE = OUTPUT_DIR / "fixture_status.csv"
MARKET_CATALOG_FILE = OUTPUT_DIR / "market_catalog.json"

REQUEST_DELAY = 0.5
TIMEOUT = 60


# ============================================================
# HTTP
# ============================================================

session = requests.Session()


def api_get(endpoint, params=None):
    if not API_KEY:
        raise RuntimeError("Missing ODDSPAPI_API_KEY environment variable.")

    request_params = dict(params or {})
    request_params["apiKey"] = API_KEY

    url = f"{BASE_URL}/{endpoint.lstrip('/')}"

    response = session.get(
        url,
        params=request_params,
        timeout=TIMEOUT,
    )

    response.raise_for_status()

    data = response.json()

    time.sleep(REQUEST_DELAY)

    return data


# ============================================================
# UTILITIES
# ============================================================

def ensure_output_directory():
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)


def save_json(path, data):
    with open(path, "w", encoding="utf-8") as file:
        json.dump(data, file, indent=2, ensure_ascii=False)


def load_csv(path):
    if not path.exists():
        return []

    with open(path, "r", newline="", encoding="utf-8") as file:
        return list(csv.DictReader(file))


def save_csv(path, rows, fieldnames):
    with open(path, "w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(
            file,
            fieldnames=fieldnames,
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
            result = result.replace(tzinfo=timezone.utc)

        return result.astimezone(timezone.utc)

    except (ValueError, TypeError):
        return None


def get_first_value(data, *keys):
    for key in keys:
        value = data.get(key)
        if value is not None:
            return value

    return None


# ============================================================
# EPL TOURNAMENT
# ============================================================

def find_epl_tournament():
    data = api_get("tournaments")

    if isinstance(data, dict):
        tournaments = data.get("tournaments", [])
    elif isinstance(data, list):
        tournaments = data
    else:
        raise RuntimeError("Unexpected tournaments response format.")

    matches = []

    for tournament in tournaments:
        name = str(
            get_first_value(
                tournament,
                "tournamentName",
                "name",
            ) or ""
        ).lower()

        category = str(
            get_first_value(
                tournament,
                "categoryName",
                "category",
            ) or ""
        ).lower()

        if name == "premier league" and category == "england":
            matches.append(tournament)

    if len(matches) != 1:
        raise RuntimeError(
            f"Could not uniquely identify EPL tournament. "
            f"Found {len(matches)} matches."
        )

    tournament = matches[0]

    tournament_id = get_first_value(
        tournament,
        "tournamentId",
        "id",
    )

    if tournament_id is None:
        raise RuntimeError("EPL tournament ID missing.")

    print(f"EPL identified: Premier League ID={tournament_id}")

    return tournament_id


# ============================================================
# FIXTURE REGISTRY
# ============================================================

def get_epl_fixtures(tournament_id):
    data = api_get(
        "fixtures",
        {
            "tournamentId": tournament_id,
        },
    )

    if isinstance(data, dict):
        fixtures = data.get("fixtures", [])
    elif isinstance(data, list):
        fixtures = data
    else:
        raise RuntimeError("Unexpected fixtures response format.")

    rows = []

    for fixture in fixtures:
        fixture_id = get_first_value(
            fixture,
            "fixtureId",
            "id",
        )

        if fixture_id is None:
            continue

        start_time = get_first_value(
            fixture,
            "trueStartTime",
            "startTime",
        )

        kickoff = parse_datetime(start_time)

        rows.append({
            "fixture_id": str(fixture_id),
            "date": kickoff.date().isoformat() if kickoff else "",
            "kickoff_utc": kickoff.isoformat() if kickoff else "",
            "home_team": get_first_value(
                fixture,
                "homeTeamName",
                "homeTeam",
            ) or "",
            "away_team": get_first_value(
                fixture,
                "awayTeamName",
                "awayTeam",
            ) or "",
        })

    if not rows:
        raise RuntimeError("No EPL fixtures returned by the API.")

    save_csv(
        FIXTURES_FILE,
        rows,
        [
            "fixture_id",
            "date",
            "kickoff_utc",
            "home_team",
            "away_team",
        ],
    )

    print(f"Fixture registry: {len(rows)}")

    return rows


# ============================================================
# MARKET CATALOGUE
# ============================================================

def get_market_catalog():
    if MARKET_CATALOG_FILE.exists():
        with open(MARKET_CATALOG_FILE, encoding="utf-8") as file:
            return json.load(file)

    data = api_get("markets")

    save_json(MARKET_CATALOG_FILE, data)

    return data


def extract_markets(data):
    if isinstance(data, list):
        return data

    if isinstance(data, dict):
        for key in ("markets", "data", "results"):
            if isinstance(data.get(key), list):
                return data[key]

    raise RuntimeError("Unexpected market catalogue structure.")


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
            handicap = float(market.get("handicap"))
        except (TypeError, ValueError):
            continue

        outcomes = market.get("outcomes", [])

        has_under = any(
            str(outcome.get("outcomeName", "")).lower() == "under"
            for outcome in outcomes
        )

        if (
            market_type == TARGET_MARKET_TYPE
            and period == TARGET_PERIOD
            and handicap == TARGET_HANDICAP
            and has_under
        ):
            candidates.append(market)

    if len(candidates) != 1:
        raise RuntimeError(
            f"Expected exactly one full-time Under 11.5 corners market. "
            f"Found {len(candidates)}."
        )

    market = candidates[0]

    under = next(
        outcome
        for outcome in market["outcomes"]
        if str(outcome.get("outcomeName", "")).lower() == "under"
    )

    print(
        f"Target market identified: {market.get('marketName')} "
        f"| Market ID: {market.get('marketId')} "
        f"| Under outcome ID: {under.get('outcomeId')}"
    )

    return market, under


# ============================================================
# HISTORICAL ODDS EXTRACTION
# ============================================================

def get_historical_odds(fixture_id):
    return api_get(
        "historical-odds",
        {
            "fixtureId": fixture_id,
            "bookmakers": BOOKMAKER,
        },
    )


def extract_target_snapshots(
    historical,
    fixture_id,
    kickoff,
    target_market_id,
    under_outcome_id,
):
    output = []

    bookmakers = historical.get("bookmakers", {})

    bookmaker_data = bookmakers.get(BOOKMAKER)

    if not bookmaker_data:
        return output, "BOOKMAKER_NOT_FOUND"

    markets = bookmaker_data.get("markets", {})

    market_data = markets.get(str(target_market_id))

    if not market_data:
        return output, "TARGET_MARKET_NOT_FOUND"

    outcomes = market_data.get("outcomes", {})

    outcome_data = outcomes.get(str(under_outcome_id))

    if not outcome_data:
        return output, "UNDER_OUTCOME_NOT_FOUND"

    players = outcome_data.get("players", {})

    for player_id, player_data in players.items():
        snapshots = player_data.get("snapshots", [])

        for snapshot in snapshots:
            created_at = parse_datetime(
                snapshot.get("createdAt")
            )

            if created_at is None:
                continue

            # Retain only snapshots before kickoff.
            if kickoff and created_at >= kickoff:
                continue

            output.append({
                "fixture_id": str(fixture_id),
                "bookmaker": BOOKMAKER,
                "market_id": str(target_market_id),
                "outcome_id": str(under_outcome_id),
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

    if output:
        return output, "COMPLETE"

    return output, "NO_PREMATCH_SNAPSHOTS"


# ============================================================
# MAIN
# ============================================================

def main():
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--max-requests",
        type=int,
        default=80,
    )

    args = parser.parse_args()

    ensure_output_directory()

    if not API_KEY:
        raise RuntimeError("ODDSPAPI_API_KEY secret is missing.")

    tournament_id = find_epl_tournament()

    fixtures = get_epl_fixtures(tournament_id)

    catalog_data = get_market_catalog()

    markets = extract_markets(catalog_data)

    target_market, under_outcome = identify_target_market(markets)

    target_market_id = str(target_market["marketId"])

    under_outcome_id = str(under_outcome["outcomeId"])

    existing_odds = load_csv(HISTORICAL_FILE)
    existing_status = load_csv(STATUS_FILE)

    processed_ids = {
        row["fixture_id"]
        for row in existing_status
        if row.get("status") == "COMPLETE"
    }

    odds_rows = existing_odds[:]

    status_rows = {
        row["fixture_id"]: row
        for row in existing_status
    }

    requests_used = 0

    for fixture in fixtures:
        fixture_id = fixture["fixture_id"]

        if fixture_id in processed_ids:
            continue

        if requests_used >= args.max_requests:
            print("Request limit reached.")
            break

        kickoff = parse_datetime(fixture["kickoff_utc"])

        print(
            f"Fetching historical odds: {fixture_id} "
            f"({fixture['date']})"
        )

        try:
            historical = get_historical_odds(fixture_id)

            requests_used += 1

            new_rows, status = extract_target_snapshots(
                historical,
                fixture_id,
                kickoff,
                target_market_id,
                under_outcome_id,
            )

            odds_rows.extend(new_rows)

            status_rows[fixture_id] = {
                "fixture_id": fixture_id,
                "date": fixture["date"],
                "home_team": fixture["home_team"],
                "away_team": fixture["away_team"],
                "status": status,
                "snapshot_count": len(new_rows),
                "last_checked_utc": datetime.now(
                    timezone.utc
                ).isoformat(),
                "error": "",
            }

            print(
                f"  Status: {status} | "
                f"Snapshots: {len(new_rows)}"
            )

        except requests.RequestException as error:
            requests_used += 1

            status_rows[fixture_id] = {
                "fixture_id": fixture_id,
                "date": fixture["date"],
                "home_team": fixture["home_team"],
                "away_team": fixture["away_team"],
                "status": "REQUEST_ERROR",
                "snapshot_count": 0,
                "last_checked_utc": datetime.now(
                    timezone.utc
                ).isoformat(),
                "error": str(error),
            }

            print(f"  Request error: {error}")

        except Exception as error:
            status_rows[fixture_id] = {
                "fixture_id": fixture_id,
                "date": fixture["date"],
                "home_team": fixture["home_team"],
                "away_team": fixture["away_team"],
                "status": "PROCESSING_ERROR",
                "snapshot_count": 0,
                "last_checked_utc": datetime.now(
                    timezone.utc
                ).isoformat(),
                "error": str(error),
            }

            print(f"  Processing error: {error}")

        save_csv(
            HISTORICAL_FILE,
            odds_rows,
            [
                "fixture_id",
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
            ],
        )

        save_csv(
            STATUS_FILE,
            list(status_rows.values()),
            [
                "fixture_id",
                "date",
                "home_team",
                "away_team",
                "status",
                "snapshot_count",
                "last_checked_utc",
                "error",
            ],
        )

    print("\n========== SCRAPER SUMMARY ==========")
    print(f"EPL fixtures: {len(fixtures)}")
    print(f"Historical requests used: {requests_used}")
    print(f"Odds snapshots stored: {len(odds_rows)}")
    print(f"Fixtures tracked: {len(status_rows)}")
    print("=====================================")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"FATAL ERROR: {error}")
        sys.exit(1)
