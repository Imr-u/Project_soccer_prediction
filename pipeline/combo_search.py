"""Find combos (one leg per game) whose total odds are close to a target. Pure search, no file formats baked in.

Each game is a dict:
    home, away
    u45      1xbet Under 4.5 price or None
    o12      1xbet "12" price or None
    corners  Pinnacle corners Under 11.0 price or None (a push at exactly 11 refunds, so it counts as 1.0)
    p_u45    model probability for Under 4.5, or None
    p_o12    model probability for the 12 leg, or None (no model yet)
    p_corners  model probability for the corners leg, or None (no model yet)

A leg is "modelled" when its model probability exists. A combo shows chance and expected value only if every leg
is modelled. Otherwise they print as n/a, because a market-implied 1/price gives an expected value of exactly 0
and would look fair when the real value is minus the bookmaker's margin. The 1/price placeholder is still used
inside the search, only as the last tie-break.

A combo with a corners leg is marked estimate: the price is Pinnacle's, but 1xbet has no corners market, so you
could not be paid that price.

Run: python3 pipeline/combo_search.py 5.0 [--file docs/combos.json] [--tol 0.10] [--top 5] [--max-legs 6]
The file is a JSON list of games, or {"games": [...]}.
"""
import argparse
import json
import math
import sys

LEG_FIELDS = (("u45", "Under 4.5 (1xbet)"), ("o12", "12 (1xbet)"), ("corners", "Corners U11.0 (Pinnacle)"))
MODEL_KEYS = {"u45": "p_u45", "o12": "p_o12", "corners": "p_corners"}
SHORT = {"u45": "Under 4.5", "o12": "12", "corners": "corners"}
TIE_DIGITS = 3        # distances to the target equal to 3 decimals count as a tie


def _price(value):
    try:
        p = float(value)
    except (TypeError, ValueError):
        return None
    return p if p > 1.0 else None


def _model_prob(value):
    try:
        p = float(value)
    except (TypeError, ValueError):
        return None
    return p if 0.0 <= p <= 1.0 else None


def _options(game):
    """(leg, price, probability, modelled) for each priced leg of a game."""
    out = []
    for key, _ in LEG_FIELDS:
        price = _price(game.get(key))
        if price is None:
            continue
        model = _model_prob(game.get(MODEL_KEYS[key]))
        out.append((key, price, model if model is not None else 1.0 / price, model is not None))
    return out


def search(games, target, tol=0.10, top=5, max_legs=6):
    """Top combos with total odds within target*(1 +- tol). Returns a list of dicts, best first."""
    lo, hi = target * (1 - tol), target * (1 + tol)
    opts = [_options(g) for g in games]
    n = len(games)
    found = []

    def record(chosen, total):
        legs = [{"home": games[i]["home"], "away": games[i]["away"], "leg": k, "price": p}
                for i, k, p, _, _ in chosen]
        refund = math.prod(1.0 if k == "corners" else p for _, k, p, _, _ in chosen)
        prob = math.prod(q for _, _, _, q, _ in chosen)
        unmodelled = [k for _, k, _, _, m in chosen if not m]
        modelled = not unmodelled
        found.append({"legs": legs, "total": total, "refund_total": refund,
                      "estimate": any(k == "corners" for _, k, _, _, _ in chosen),
                      "prob": prob, "modelled": modelled, "unmodelled": unmodelled,
                      "ev": prob * total - 1 if modelled else None})

    def walk(start, chosen, total):
        if chosen and lo <= total <= hi:
            record(chosen, total)
        if len(chosen) == max_legs:
            return
        for j in range(start, n):
            for key, price, prob, modelled in opts[j]:
                t = total * price
                if t <= hi:
                    walk(j + 1, chosen + [(j, key, price, prob, modelled)], t)

    walk(0, [], 1.0)
    found.sort(key=lambda c: (round(abs(c["total"] - target) / target, TIE_DIGITS), c["estimate"],
                              -c["prob"], len(c["legs"])))
    return found[:top]


def format_combo(rank, c):
    names = dict(LEG_FIELDS)
    lines = [f"#{rank}  total {c['total']:.2f}" + (f"  (if corners refund: {c['refund_total']:.2f})" if c["estimate"] else "")]
    for leg in c["legs"]:
        lines.append(f"    {leg['home']} v {leg['away']}: {names[leg['leg']]} @ {leg['price']:.2f}")
    if c["modelled"]:
        lines.append(f"    chance {100 * c['prob']:.1f}%  expected value {c['ev']:+.2f} per unit")
    else:
        missing = ", ".join(sorted({SHORT[k] for k in c["unmodelled"]}, key=list(SHORT.values()).index))
        lines.append(f"    chance / EV: n/a (no model yet for: {missing})")
    if c["estimate"]:
        lines.append("    ESTIMATE: corners price is Pinnacle's; 1xbet has no corners market")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("target", type=float, help="target total odds, e.g. 5.0")
    ap.add_argument("--file", default="docs/combos.json")
    ap.add_argument("--tol", type=float, default=0.10)
    ap.add_argument("--top", type=int, default=5)
    ap.add_argument("--max-legs", type=int, default=6)
    args = ap.parse_args(argv)
    with open(args.file, encoding="utf-8") as f:
        data = json.load(f)
    games = data["games"] if isinstance(data, dict) else data
    result = search(games, args.target, args.tol, args.top, args.max_legs)
    if not result:
        print(f"No combo within {args.tol:.0%} of {args.target} from {len(games)} games.")
        return 1
    print("\n\n".join(format_combo(i, c) for i, c in enumerate(result, 1)))
    return 0


if __name__ == "__main__":
    sys.exit(main())