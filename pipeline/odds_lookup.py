"""Prices for the site, read from the stored Odds API snapshots (alpha_source/odds/<bookmaker>/<season>.csv).

fetch_odds.py writes one row per game per bookmaker, once, when the fixture first appears, and never changes it.
A game's price is shown only if that row was fetched within WINDOW (8 hours) of the round's announcement, either
side. Outside the window the price is treated as missing, because it would not be the price at announcement.

  goals    Under 4.5 goals at 1xbet       (column odds_u45)
  corners  Under 11.0 corners at Pinnacle (column odds_u11); 1xbet has no corners market in this source

A round gets an "odds" block only if at least one of its games has a stored snapshot. Older rounds, announced
before the odds tables existed, get none, so nothing is shown for them. The combined odds is the product of the
picked legs' prices, and only exists when every picked leg has a price.

price_warnings() lists the rounds announced since ODDS_LIVE_FROM that ended up without a full set of prices, so the
validate steps can warn about them. It only reports; it never fails a run.
"""
import csv
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ODDS_DIR = ROOT / "alpha_source" / "odds"
WINDOW = timedelta(hours=8)
ODDS_LIVE_FROM = "2026-12-14"          # rounds announced before this date never had odds, so they never warn
BOOKS = ("1xbet", "pinnacle")
BETS = {"goals": {"book": "1xbet", "column": "odds_u45", "label": "Under 4.5"},
        "corners": {"book": "pinnacle", "column": "odds_u11", "label": "Under 11.0", "line": 11.0}}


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


def leg_price(odds, market, season, home, away, announced_at):
    """(price, None) if the game has a usable price, else (None, reason)."""
    bet = BETS[market]
    row = odds.get((bet["book"], season, home, away))
    if row is None:
        return None, "no_snapshot"
    try:
        price = float(row[bet["column"]])
    except (KeyError, TypeError, ValueError):
        return None, "not_offered"
    if abs(_ts(row["fetched_at"]) - _ts(announced_at)) > WINDOW:
        return None, "outside_window"
    return price, None


def covered(odds, market, rows):
    """True if at least one game of the round (log rows with season, home, away) has a stored snapshot."""
    book = BETS[market]["book"]
    return any((book, r["season"], r["home"], r["away"]) in odds for r in rows)


def round_odds(market, prices, is_covered):
    """The 'odds' block for a round, or None if none of its games has a snapshot."""
    if not is_covered:
        return None
    bet = BETS[market]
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
        if market == "corners" and abs(w.get("line", 0) - BETS["corners"]["line"]) > 1e-9:
            continue
        block = w.get("odds")
        label = f"{market} round {w['id']} ({w['model']})"
        if block is None:
            out.append(f"{label}: no stored price for any game; check the fetch odds step")
        elif block["combined"] is None:
            out.append(f"{label}: {block['reason']}")
    return out