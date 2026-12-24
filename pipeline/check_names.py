"""List Odds API team names that leagues.py doesn't know. Uses the events endpoint, which costs 0 credits.

Usage:  THE_ODDS_API_KEY=... THE_ODDS_API_KEY_2=... python pipeline/check_names.py
"""
import json
import os
import sys
import urllib.parse
import urllib.request

from leagues import LEAGUES
from teams import UnknownTeam, canon

bad = 0
for lg in LEAGUES.values():
    key = os.environ.get(lg.key_env, "").strip()
    if not key:
        print(f"{lg.name}: {lg.key_env} is not set")
        bad += 1
        continue
    url = f"https://api.the-odds-api.com/v4/sports/{lg.sport_key}/events?" + urllib.parse.urlencode({"apiKey": key})
    try:
        with urllib.request.urlopen(url, timeout=30) as resp:
            events = json.load(resp)
    except OSError as e:
        print(f"{lg.name}: request failed ({getattr(e, 'code', 'network error')})")
        bad += 1
        continue
    names = {e[k] for e in events for k in ("home_team", "away_team")}
    unknown = []
    for n in sorted(names):
        try:
            if canon(n) not in lg.teams:
                unknown.append(n)
        except UnknownTeam:
            unknown.append(n)
    bad += bool(unknown)
    print(f"{lg.name}: {len(names)} names, unknown: {unknown or 'none'}")
sys.exit(1 if bad else 0)