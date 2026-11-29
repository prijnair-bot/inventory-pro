"""Gold price in Australian dollars per gram.

Live price: gold in US dollars per troy ounce from gold-api.com, converted with
the US→AU exchange rate from frankfurter.app (European Central Bank rates).
Both are free and need no key. If either is unreachable, a manual price from
the config is used, and failing that the gold lines are left out.
"""

from __future__ import annotations

import json
import urllib.request

TROY_OUNCE_GRAMS = 31.1034768
GOLD_URL = "https://api.gold-api.com/price/XAU"
FX_URL = "https://api.frankfurter.app/latest?from=USD&to=AUD"


def _get_json(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "spendwatch/0.2"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read())


def gold_aud_per_gram(fetch=_get_json) -> float | None:
    try:
        usd_oz = float(fetch(GOLD_URL)["price"])
        aud_per_usd = float(fetch(FX_URL)["rates"]["AUD"])
    except Exception:
        return None
    return round(usd_oz * aud_per_usd / TROY_OUNCE_GRAMS, 2)


def gold_price(cfg, state=None, today=None, fetch=_get_json) -> tuple[float | None, str]:
    """(price per gram in AUD, where it came from). Remembers the last live price
    per month in state so month-on-month change can be shown."""
    live = gold_aud_per_gram(fetch)
    if live:
        if state is not None and today is not None:
            hist = state.data.setdefault("gold", {})
            hist.setdefault(today.strftime("%Y-%m"), live)
            hist["latest"] = live
        return live, "live"
    if cfg.gold_price_per_gram:
        return cfg.gold_price_per_gram, "manual"
    if state is not None and state.data.get("gold", {}).get("latest"):
        return state.data["gold"]["latest"], "last known"
    return None, ""


def gold_change_this_month(state, today, price: float | None) -> float | None:
    """Percent change since the first price seen this month."""
    if not price or state is None:
        return None
    first = state.data.get("gold", {}).get(today.strftime("%Y-%m"))
    if not first:
        return None
    return round((price - first) / first * 100, 1)
