"""Prices for the site, read from the stored Odds API snapshots (alpha_source/odds/<bookmaker>/<season>.csv).

fetch_odds.py writes one row per game per bookmaker, once, when the fixture first appears, and never changes it.
A stored price counts whatever its age. There is no cutoff: the age (hours between the fetch and the round's
announcement) is reported instead, and anything older than STALE_HOURS is flagged so it can be warned about.

  goals    Under 4.5 goals at 1xbet       (column odds_u45)
  corners  Under 11.0 corners at Pinnacle (column odds_u11); 1xbet has no corners market in this source
  twelve   "12" (no draw) at 1xbet        (column odds_12)

A round gets an "odds" block only if at least one of its games has a stored snapshot. Older rounds, announced
before the odds tables existed, get none, so nothing is shown for them. The combined odds is the product of the
picked legs' prices, and only exists when every picked leg has a price.

price_warnings() lists the rounds announced since ODDS_LIVE_FROM that ended up without a full set of prices, and
stale_warnings() the priced legs older than STALE_HOURS. Both only report; they never fail a run.
"""
import csv
import math
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ODDS_DIR = ROOT / "alpha_source" / "odds"
STALE_HOURS = 24                       # a price fetched more than this far from the announcement is flagged
ODDS_LIVE_FROM = "2026-12-14"          # rounds announced before this date never had odds, so they never warn
BOOKS = ("1xbet", "pinnacle", "unibet")
SWITCH = "2026-12-28T00:00:00Z"        # goals and 12 rounds announced from here on are priced at Unibet
BETS = {"goals": {"book": "1xbet", "column": "odds_u45", "label": "Under 4.5"},
        "corners": {"book": "pinnacle", "column": "odds_u11", "label": "Under 11.0", "line": 11.0},
        "twelve": {"book": "1xbet", "column": "odds_12", "label": "12"}}
UNIBET = {"goals": {"book": "unibet", "column": "odds_u45", "label": "Under 4.5"},
          "corners": {"book": "unibet", "column": "odds_u105", "label": "Under 10.5 (reference price)", "line": 10.5},
          "twelve": {"book": "unibet", "column": "odds_12", "label": "12"}}
CORNER_LINES = (BETS["corners"]["line"], UNIBET["corners"]["line"])      # lines that have a price source


def bet_for(market, announced_at=None, line=None):
    """Which book and column price a round. Corners go by the round's line, goals and 12 by announcement time."""
    if market == "corners":
        return UNIBET[market] if line == UNIBET[market]["line"] else BETS[market]
    return UNIBET[market] if announced_at and announced_at >= SWITCH else BETS[market]


def _ts(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(timezone.utc)


def load_odds(odds_dir=ODDS_DIR):
    """{(bookmaker, season, home, away): row} from the Odds API tables. The earliest fetch of a game wins.

    Files in another format (for example an old backfill file) have no event_id column and are skipped.
    """
    out = {}
    for book in BOOKS:
        for path in sorted((Path(odds_dir) / book).glob("*.csv")):
            with open(path, encoding="utf-8", newline="") as f:
                for r in csv.DictReader(f):
                    if "event_id" not in r or not r.get("fetched_at"):
                        continue
                    key = (book, r["season"], r["home"], r["away"])
                    if key not in out or r["fetched_at"] < out[key]["fetched_at"]:
                        out[key] = r
    return out


def leg_price(odds, market, season, home, away, announced_at=None, line=None):
    """(price, None) if the game has a stored price, else (None, reason)."""
    bet = bet_for(market, announced_at, line)
    row = odds.get((bet["book"], season, home, away))
    if row is None:
        return None, "no_snapshot"
    try:
        return float(row[bet["column"]]), None
    except (KeyError, TypeError, ValueError):
        return None, "not_offered"


def price_age_hours(odds, market, season, home, away, announced_at, line=None):
    """Hours from the fetch to the announcement (negative = fetched after it), or None without a snapshot."""
    row = odds.get((bet_for(market, announced_at, line)["book"], season, home, away))
    if row is None or not row.get("fetched_at"):
        return None
    return round((_ts(announced_at) - _ts(row["fetched_at"])).total_seconds() / 3600, 1)


def covered(odds, market, rows, line=None):
    """True if at least one game of the round (log rows with season, home, away) has a stored snapshot."""
    book = bet_for(market, rows[0].get("announced_at") if rows else None, line)["book"]
    return any((book, r["season"], r["home"], r["away"]) in odds for r in rows)


def round_odds(market, prices, is_covered, announced_at=None, line=None):
    """The 'odds' block for a round, or None if none of its games has a snapshot."""
    if not is_covered:
        return None
    bet = bet_for(market, announced_at, line)
    missing = sum(1 for p in prices if p is None)
    combined = None if (missing or not prices) else round(math.prod(prices), 2)
    return {"label": bet["label"], "book": bet["book"], "combined": combined,
            "reason": None if combined is not None else f"no price for {missing} of {len(prices)} picks"}


def price_warnings(weeks, market):
    """One message per round announced since ODDS_LIVE_FROM that has no full set of prices.

    Silent for older rounds and, for corners, for rounds on any line other than the priced one (corners-v1).
    """
    out = []
    for w in weeks:
        if w["announced_at"][:10] < ODDS_LIVE_FROM:
            continue
        if market == "corners" and w.get("line", 0) not in CORNER_LINES:
            continue
        block = w.get("odds")
        label = f"{market} round {w['id']} ({w['model']})"
        if block is None:
            out.append(f"{label}: no stored price for any game; check the fetch odds step")
        elif block["combined"] is None:
            out.append(f"{label}: {block['reason']}")
    return out


def stale_warnings(weeks, market):
    """One message per priced leg whose price was fetched more than STALE_HOURS from the announcement.

    Needs each pick to carry "age_hours" (from price_age_hours). Picks without a price or an age are skipped.
    """
    out = []
    for w in weeks:
        if w["announced_at"][:10] < ODDS_LIVE_FROM:
            continue
        for p in w["picks"]:
            age = p.get("age_hours")
            if p.get("odds") is not None and age is not None and abs(age) > STALE_HOURS:
                out.append(f"{market} round {w['id']}: {p['home']} v {p['away']} price is {abs(age):.0f}h "
                           f"{'older' if age > 0 else 'newer'} than the announcement")
    return out