"""Build data/fixtures_all.csv: every game of the current window in every league, with the odds the models need.

Games and kickoffs come from The Odds API events list (free), so a game is here even if football-data has not
listed it. Odds, per game: football-data's (data/fixtures*.csv, Avg else B365, as backtested) when listed,
otherwise Unibet's. Unibet odds are fetched once and then reused from the previous file.

Window (UK time): two blocks, the current one (Fri-Mon or Tue-Thu) and the one after it. A game still missing
odds is asked again at most once every RETRY_EVERY.

Credits: none while football-data has the odds. Otherwise 2 per league (h2h + totals), plus 1 per game whose
main totals line is not 2.5. Never goes below RESERVE per key.

Usage:  python pipeline/build_fixtures.py [--now 2027-01-01T18:00:00Z]
Exit codes: 0 ok, 1 a league failed (its previous rows are kept; other leagues are still written).
"""
import argparse
import csv
import os
import sys
from datetime import datetime, timedelta, timezone

from fetch_odds import RESERVE, api_get, ts
from leagues import LEAGUES, ROOT
from pick_model import LONDON, parse_date
from teams import canon
from update_fixtures import fixtures_name

DATA = ROOT / "data"
OUT_NAME = "fixtures_all.csv"
H2H = ("H", "D", "A")
OU = (">2.5", "<2.5")
FIELDS = (["Div", "Date", "Time", "HomeTeam", "AwayTeam"] + [b + s for b in ("Avg", "B365") for s in H2H + OU]
          + ["src_1x2", "src_ou25", "event_id", "odds_u45", "odds_o45", "tried_at"])
BOOK = "unibet"
RETRY_EVERY = timedelta(hours=4)


def block_start(day):
    """First day of the block a date belongs to: Tuesday for Tue-Thu, Friday for Fri-Mon."""
    wd = day.weekday()
    return day - timedelta(days=wd - 1 if wd in (1, 2, 3) else (wd - 4) % 7)


def next_block(start):
    return start + timedelta(days=3 if start.weekday() == 1 else 4)


def window_end(now):
    """First moment after the block following the current one, UK time."""
    day = next_block(next_block(block_start(now.astimezone(LONDON).date())))
    return datetime(day.year, day.month, day.day, tzinfo=LONDON)


def read_csv(path):
    if not path.exists():
        return []
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def has(row, suffixes):
    return any(all(row.get(b + s) for s in suffixes) for b in ("Avg", "B365"))


def team(lg, name):
    found = canon(name, "the-odds-api")
    if found not in lg.teams:
        raise ValueError(f"{name!r} is not a {lg.name} team")
    return found


def unibet_prices(event):
    """(h2h prices, 2.5 goal prices) from one event's Unibet markets; {} for what is missing."""
    one_x_two, ou = {}, {}
    for book in event.get("bookmakers", []):
        if book.get("key") != BOOK:
            continue
        for market in book.get("markets", []):
            for o in market.get("outcomes", []):
                if market["key"] == "h2h":
                    col = {event["home_team"]: "H", "Draw": "D", event["away_team"]: "A"}.get(o["name"])
                    if col:
                        one_x_two[col] = o["price"]
                elif market["key"] in ("totals", "alternate_totals") and o.get("point") == 2.5:
                    col = {"Over": ">2.5", "Under": "<2.5"}.get(o["name"])
                    if col:
                        ou[col] = o["price"]
    return (one_x_two if len(one_x_two) == 3 else {}), (ou if len(ou) == 2 else {})


def build_league(lg, key, now, data_dir, previous, get):
    events, headers = get(f"/sports/{lg.sport_key}/events", key, dateFormat="iso")        # free
    remaining = int(float(headers.get("x-requests-remaining") or 10**6))
    listed = {(r["HomeTeam"].strip(), r["AwayTeam"].strip()): r
              for r in read_csv(data_dir / fixtures_name(lg.div)) if r.get("Div") == lg.div}
    games = []
    for ev in events:
        kickoff = ts(ev["commence_time"])
        if not now < kickoff < window_end(now):
            continue
        home, away = team(lg, ev["home_team"]), team(lg, ev["away_team"])
        local = kickoff.astimezone(LONDON)
        row = dict.fromkeys(FIELDS, "")
        row.update(Div=lg.div, Date=local.strftime("%d/%m/%Y"), Time=local.strftime("%H:%M"),
                   HomeTeam=home, AwayTeam=away, event_id=ev["id"])
        saved = previous.get((lg.div, home, away), {})
        row.update(odds_u45=saved.get("odds_u45") or "", odds_o45=saved.get("odds_o45") or "", tried_at=saved.get("tried_at") or "")
        sources = (listed.get((home, away), {}), previous.get((lg.div, home, away), {}))
        for suffixes, src in ((H2H, "src_1x2"), (OU, "src_ou25")):
            fd, old = sources
            if has(fd, suffixes):
                row.update({b + s: fd.get(b + s, "") for b in ("Avg", "B365") for s in suffixes})
                row[src] = "football-data"
            elif old.get(src) == BOOK:
                row.update({"Avg" + s: old["Avg" + s] for s in suffixes})
                row[src] = BOOK
        games.append((ev["id"], row))

    def fill(row, one_x_two, ou):
        for values, src in ((one_x_two, "src_1x2"), (ou, "src_ou25")):
            if values and not row[src]:
                row.update({"Avg" + s: v for s, v in values.items()})
                row[src] = BOOK

    wanting = [(i, r) for i, r in games if not (r["src_1x2"] and r["src_ou25"])
               and (not r["tried_at"] or now - ts(r["tried_at"]) >= RETRY_EVERY)]
    if wanting and remaining - 2 >= RESERVE:
        odds, headers = get(f"/sports/{lg.sport_key}/odds", key, markets="h2h,totals", bookmakers=BOOK,
                            oddsFormat="decimal", dateFormat="iso")
        remaining = int(float(headers.get("x-requests-remaining") or remaining - 2))
        by_id = {e["id"]: e for e in odds}
        for event_id, row in wanting:
            row["tried_at"] = now.strftime("%Y-%m-%dT%H:%M:%SZ")
            if event_id in by_id:
                fill(row, *unibet_prices(by_id[event_id]))
            if row["src_1x2"] and not row["src_ou25"] and remaining - 1 >= RESERVE:
                data, headers = get(f"/sports/{lg.sport_key}/events/{event_id}/odds", key,
                                    markets="alternate_totals", bookmakers=BOOK, oddsFormat="decimal")
                remaining = int(float(headers.get("x-requests-remaining") or remaining - 1))
                fill(row, *unibet_prices(data))
                for o in (o for bk in data.get("bookmakers", []) if bk.get("key") == BOOK
                          for m in bk.get("markets", []) for o in m.get("outcomes", [])):
                    if o.get("point") == 4.5 and o["name"] in ("Under", "Over"):
                        row["odds_u45" if o["name"] == "Under" else "odds_o45"] = o["price"]   # already paid for
    return [r for _, r in games], remaining


def build(now, data_dir=DATA, get=api_get, env=os.environ):
    out = data_dir / OUT_NAME
    previous = {(r["Div"], r["HomeTeam"], r["AwayTeam"]): r for r in read_csv(out)}
    rows, failed = [], 0
    for lg in LEAGUES.values():
        key = env.get(lg.key_env, "").strip()
        try:
            if not key:
                raise RuntimeError(f"{lg.key_env} is not set")
            games, remaining = build_league(lg, key, now, data_dir, previous, get)
            missing = sum(not (g["src_1x2"] and g["src_ou25"]) for g in games)
            print(f"{lg.name}: {len(games)} games, {missing} without full odds, {remaining} credits left")
        except (RuntimeError, ValueError, KeyError, OSError) as e:
            print(f"ERROR: {lg.name}: {e}", file=sys.stderr)
            failed += 1
            games = []
            for (div, _, _), r in previous.items():
                d = parse_date(r["Date"])
                hh, mm = map(int, r["Time"].split(":"))
                if div == lg.div and datetime(d.year, d.month, d.day, hh, mm, tzinfo=LONDON) > now:
                    games.append(r)
        rows += games
    rows.sort(key=lambda r: (parse_date(r["Date"]), r["Time"], r["Div"], r["HomeTeam"]))
    data_dir.mkdir(parents=True, exist_ok=True)
    with open(out, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    return 1 if failed else 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--now")
    args = ap.parse_args()
    now = datetime.fromisoformat(args.now.replace("Z", "+00:00")) if args.now else datetime.now(timezone.utc)
    return build(now)


if __name__ == "__main__":
    sys.exit(main())