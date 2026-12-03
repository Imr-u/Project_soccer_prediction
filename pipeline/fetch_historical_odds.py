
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
API_KEY = os.getenv("ODDSPAPI_API_KEY", "").strip()

SPORT_ID = 10
BOOKMAKER = "1xbet"
EPL_NAME = "Premier League"

HISTORICAL_START = "2026-01-01"

REQUEST_DELAY = 6
FIXTURE_DELAY = 2
TIMEOUT = 60

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "enrichment" / "odds_api"

FIXTURES_FILE = OUT / "fixtures.csv"
ODDS_FILE = OUT / "historical_odds.csv"
STATUS_FILE = OUT / "fixture_status.csv"
MARKET_FILE = OUT / "market_catalog.json"

FIXTURE_FIELDS = [
    "fixture_id", "tournament_id", "tournament_name",
    "kickoff_utc", "status", "home", "away"
]

ODDS_FIELDS = [
    "fixture_id", "kickoff_utc", "home", "away",
    "bookmaker", "market_id", "market_name",
    "handicap", "outcome_id", "outcome_name",
    "player_id", "created_at_utc", "price",
    "active", "limit", "exchange_meta"
]

STATUS_FIELDS = [
    "fixture_id", "home", "away", "kickoff_utc",
    "status", "snapshot_count", "message",
    "last_attempt_utc"
]


# ============================================================
# GENERAL HELPERS
# ============================================================

def now_utc():
    return datetime.now(timezone.utc)


def parse_time(value):
    if not value:
        return None

    value = str(value).replace("Z", "+00:00")
    result = datetime.fromisoformat(value)

    if result.tzinfo is None:
        result = result.replace(tzinfo=timezone.utc)

    return result.astimezone(timezone.utc)


def read_csv(path):
    if not path.exists():
        return []

    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def write_csv(path, fields, rows):
    path.parent.mkdir(parents=True, exist_ok=True)

    temp = path.with_suffix(".tmp")

    with open(temp, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=fields,
            extrasaction="ignore",
            lineterminator="\n"
        )
        writer.writeheader()
        writer.writerows(rows)

    temp.replace(path)


def upsert(rows, new_rows, key_fields):
    indexed = {}

    for row in rows + new_rows:
        key = tuple(str(row.get(k, "")) for k in key_fields)
        indexed[key] = row

    return list(indexed.values())


# ============================================================
# API CLIENT
# ============================================================

class OddsPapi:

    def __init__(self, api_key):
        self.session = requests.Session()
        self.api_key = api_key
        self.last_request = {}

    def get(self, endpoint, params=None, delay=1):

        url = f"{BASE_URL}/{endpoint}"

        elapsed = time.monotonic() - self.last_request.get(endpoint, 0)

        if elapsed < delay:
            time.sleep(delay - elapsed)

        request_params = {
            "apiKey": self.api_key
        }

        if params:
            request_params.update(params)

        response = self.session.get(
            url,
            params=request_params,
            timeout=TIMEOUT
        )

        self.last_request[endpoint] = time.monotonic()

        if response.status_code == 429:
            raise RuntimeError(
                f"Rate limited by OddsPapi: {response.text[:300]}"
            )

        response.raise_for_status()

        data = response.json()

        if isinstance(data, dict) and data.get("errors"):
            raise RuntimeError(f"API error: {data['errors']}")

        return data


# ============================================================
# 1. DISCOVER EPL
# ============================================================

def discover_epl(api):

    tournaments = api.get(
        "tournaments",
        {"sportId": SPORT_ID, "language": "en"}
    )

    matches = [
        t for t in tournaments
        if t.get("tournamentName", "").lower() == EPL_NAME.lower()
        and t.get("categoryName", "").lower() == "england"
    ]

    if len(matches) != 1:
        raise RuntimeError(
            f"Could not uniquely identify EPL. Matches: {matches}"
        )

    tournament = matches[0]

    print(
        f"EPL identified: {tournament['tournamentName']} "
        f"ID={tournament['tournamentId']}"
    )

    return tournament


# ============================================================
# 2. DISCOVER FIXTURES
# ============================================================

def discover_fixtures(api, tournament):

    data = api.get(
        "fixtures",
        {
            "tournamentId": tournament["tournamentId"],
            "language": "en"
        },
        delay=FIXTURE_DELAY
    )

    fixtures = []

    cutoff = parse_time(HISTORICAL_START + "T00:00:00Z")

    for f in data:

        kickoff = f.get("trueStartTime") or f.get("startTime")
        parsed = parse_time(kickoff)

        if not parsed or parsed < cutoff:
            continue

        fixture_id = f.get("fixtureId")

        if not fixture_id:
            continue

        fixtures.append({
            "fixture_id": str(fixture_id),
            "tournament_id": str(tournament["tournamentId"]),
            "tournament_name": f.get(
                "tournamentName", EPL_NAME
            ),
            "kickoff_utc": parsed.isoformat(),
            "status": f.get("statusName", ""),
            "home": f.get("participant1Name", ""),
            "away": f.get("participant2Name", "")
        })

    return fixtures


# ============================================================
# 3. DOWNLOAD MARKET CATALOGUE
# ============================================================

def get_market_catalog(api, refresh=False):

    if MARKET_FILE.exists() and not refresh:
        with open(MARKET_FILE, encoding="utf-8") as f:
            return json.load(f)

    markets = api.get(
        "markets",
        {"language": "en"}
    )

    MARKET_FILE.parent.mkdir(parents=True, exist_ok=True)

    with open(MARKET_FILE, "w", encoding="utf-8") as f:
        json.dump(markets, f, indent=2, ensure_ascii=False)

    return markets


def identify_corner_market(markets):

    candidates = []

    for market in markets:

        name = str(market.get("marketName", "")).lower()

        try:
            handicap = float(market.get("handicap"))
        except (TypeError, ValueError):
            continue

        period = str(market.get("period", "")).lower()

        if (
            int(market.get("sportId", -1)) == SPORT_ID
            and "corner" in name
            and handicap == 11.5
            and period in ("fulltime", "full_time", "match")
        ):
            candidates.append(market)

    if len(candidates) != 1:

        print("\nCould not uniquely identify Under 11.5 corner market.")

        for market in candidates:
            print(json.dumps(market, ensure_ascii=False))

        raise RuntimeError(
            "Inspect enrichment/odds_api/market_catalog.json. "
            "Do not guess the market ID."
        )

    return candidates[0]


# ============================================================
# 4. EXTRACT HISTORICAL SNAPSHOTS
# ============================================================

def extract_snapshots(historical, fixture, market):

    bookmaker = (
        historical
        .get("bookmakers", {})
        .get(BOOKMAKER, {})
    )

    markets = bookmaker.get("markets", {})

    market_id = str(market["marketId"])

    target = markets.get(market_id, {})

    outcome_names = {
        str(o["outcomeId"]): str(o.get("outcomeName", ""))
        for o in market.get("outcomes", [])
    }

    kickoff = parse_time(fixture["kickoff_utc"])

    rows = []
    found_outcomes = set()

    for outcome_id, outcome in target.get("outcomes", {}).items():

        outcome_name = outcome_names.get(
            str(outcome_id),
            f"UNKNOWN:{outcome_id}"
        )

        found_outcomes.add(outcome_name.strip().lower())

        players = outcome.get("players", {})

        for player_id, player_data in players.items():

            snapshots = (
                player_data if isinstance(player_data, list)
                else [player_data] if isinstance(player_data, dict)
                else []
            )

            for snapshot in snapshots:

                created = parse_time(snapshot.get("createdAt"))

                if not created or created >= kickoff:
                    continue

                rows.append({
                    "fixture_id": fixture["fixture_id"],
                    "kickoff_utc": fixture["kickoff_utc"],
                    "home": fixture["home"],
                    "away": fixture["away"],
                    "bookmaker": BOOKMAKER,
                    "market_id": market_id,
                    "market_name": market.get("marketName", ""),
                    "handicap": market.get("handicap", ""),
                    "outcome_id": str(outcome_id),
                    "outcome_name": outcome_name,
                    "player_id": str(player_id),
                    "created_at_utc": created.isoformat(),
                    "price": snapshot.get("price"),
                    "active": snapshot.get("active"),
                    "limit": snapshot.get("limit"),
                    "exchange_meta": json.dumps(
                        snapshot.get("exchangeMeta"),
                        ensure_ascii=False
                    )
                })

    return rows, found_outcomes


# ============================================================
# 5. MAIN SCRAPER
# ============================================================

def main():

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--max-requests",
        type=int,
        default=80
    )

    parser.add_argument(
        "--refresh-market-catalog",
        action="store_true"
    )

    args = parser.parse_args()

    if not API_KEY:
        print("ODDSPAPI_API_KEY is not set.")
        return 1

    OUT.mkdir(parents=True, exist_ok=True)

    api = OddsPapi(API_KEY)

    try:

        # Discover EPL
        tournament = discover_epl(api)

        # Discover fixtures
        discovered = discover_fixtures(api, tournament)

        fixtures = upsert(
            read_csv(FIXTURES_FILE),
            discovered,
            ["fixture_id"]
        )

        fixtures.sort(key=lambda x: x["kickoff_utc"])

        write_csv(FIXTURES_FILE, FIXTURE_FIELDS, fixtures)

        print(f"Fixture registry: {len(fixtures)}")

        # Resolve target market
        markets = get_market_catalog(
            api,
            refresh=args.refresh_market_catalog
        )

        market = identify_corner_market(markets)

        print(
            f"Target market: {market['marketName']} "
            f"ID={market['marketId']}"
        )

        # Existing progress
        statuses = {
            r["fixture_id"]: r
            for r in read_csv(STATUS_FILE)
        }

        odds = read_csv(ODDS_FILE)

        complete = {
            fid for fid, row in statuses.items()
            if row["status"] == "COMPLETE"
        }

        # Historical collection
        now = now_utc()
        used = 0

        for fixture in fixtures:

            fixture_id = fixture["fixture_id"]

            if fixture_id in complete:
                continue

            kickoff = parse_time(fixture["kickoff_utc"])

            # Do not query fixtures that haven't started yet
            if kickoff > now:
                continue

            if used >= args.max_requests:
                print("Request limit reached. Resume next run.")
                break

            print(
                f"\nFetching {fixture['home']} vs {fixture['away']} "
                f"| {fixture['kickoff_utc']}"
            )

            status = {
                "fixture_id": fixture_id,
                "home": fixture["home"],
                "away": fixture["away"],
                "kickoff_utc": fixture["kickoff_utc"],
                "status": "REQUEST_ERROR",
                "snapshot_count": 0,
                "message": "",
                "last_attempt_utc": now_utc().isoformat()
            }

            try:

                historical = api.get(
                    "historical-odds",
                    {
                        "fixtureId": fixture_id,
                        "bookmakers": BOOKMAKER
                    },
                    delay=REQUEST_DELAY
                )

                used += 1

                bookmaker_exists = (
                    BOOKMAKER in historical.get("bookmakers", {})
                )

                if not bookmaker_exists:

                    status["status"] = "BOOKMAKER_NOT_FOUND"
                    status["message"] = "1xbet missing from response"

                else:

                    new_rows, found = extract_snapshots(
                        historical,
                        fixture,
                        market
                    )

                    odds = upsert(
                        odds,
                        new_rows,
                        [
                            "fixture_id", "bookmaker",
                            "market_id", "outcome_id",
                            "player_id", "created_at_utc"
                        ]
                    )

                    write_csv(ODDS_FILE, ODDS_FIELDS, odds)

                    # Required outcome labels must be confirmed
                    missing = {"1", "2"} - found

                    status["snapshot_count"] = len(new_rows)

                    if missing:

                        status["status"] = "OUTCOME_INCOMPLETE"
                        status["message"] = (
                            f"Missing outcomes: {missing}. "
                            f"Found: {found}"
                        )

                    elif not new_rows:

                        status["status"] = "NO_PREMATCH_SNAPSHOTS"
                        status["message"] = "No pre-kickoff snapshots"

                    else:

                        status["status"] = "COMPLETE"
                        status["message"] = "Required outcomes collected"

            except requests.HTTPError as error:

                code = (
                    error.response.status_code
                    if error.response is not None else None
                )

                status["status"] = (
                    "NO_HISTORICAL_DATA"
                    if code == 404 else "REQUEST_ERROR"
                )

                status["message"] = str(error)

            except Exception as error:

                status["status"] = "REQUEST_ERROR"
                status["message"] = str(error)

            statuses[fixture_id] = status

            write_csv(
                STATUS_FILE,
                STATUS_FIELDS,
                list(statuses.values())
            )

            print(
                f"Status: {status['status']} | "
                f"Snapshots: {status['snapshot_count']}"
            )

        print("\n========== SUMMARY ==========")
        print("Requests used:", used)
        print("Fixtures:", len(fixtures))
        print("Odds records:", len(odds))

        summary = {}

        for row in statuses.values():
            state = row["status"]
            summary[state] = summary.get(state, 0) + 1

        print("Fixture statuses:", summary)
        print("Output:", OUT)

        return 0

    except Exception as error:

        print("FATAL ERROR:", error)
        return 1


if __name__ == "__main__":
    sys.exit(main())
