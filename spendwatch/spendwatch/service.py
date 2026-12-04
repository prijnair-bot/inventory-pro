"""The two jobs SpendWatch does, independent of where it runs.

- run_checks: fetch recent transactions, work out which alerts are due, send them.
- answer_update: reply to one Telegram message.

The command line (`python -m spendwatch run` / `poll`) and the Firebase functions
(main.py) both call these.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from .bot import Context, handle
from .categorize import Categorizer
from .config import Config
from .engine import Engine
from .state import State

REFRESH_EVERY_HOURS = 3  # how often to ask Basiq to pull fresh data from the banks


def since_date(cfg: Config, now: datetime):
    today = now.date()
    return min(today - timedelta(days=cfg.lookback_days), today.replace(day=1) - timedelta(days=7))


def load_live(cfg: Config, now: datetime, refresh: bool = True, fetch=None):
    """Categorised transactions and balances from Open Banking."""
    if fetch is None:
        from .sources.basiq import fetch
    txns, balances = fetch(cfg, since_date(cfg, now), refresh=refresh)
    txns = [t for t in txns if t.date <= now.date()]
    Categorizer(cfg).apply(txns)
    return txns, balances


def should_refresh(state: State, now: datetime) -> bool:
    last = state.data.get("basiq_refreshed")
    if not last:
        return True
    try:
        return now - datetime.fromisoformat(last) >= timedelta(hours=REFRESH_EVERY_HOURS)
    except ValueError:
        return True


def extras(cfg: Config, state: State | None, now: datetime, ai_enabled: bool = True):
    """The AI helper and today's gold price (with this month's change)."""
    from . import prices
    from .ai import AI

    ai = AI(cfg)
    if not ai_enabled:
        ai.enabled = False
    price, _source = prices.gold_price(cfg, state, now.date())
    change = prices.gold_change_this_month(state, now.date(), price)
    return ai, price, change


def run_checks(cfg: Config, state: State, now: datetime, notifier, load=None, ai_enabled: bool = True):
    """Returns (transactions checked, messages sent)."""
    if load is None:
        refresh = should_refresh(state, now)
        txns, balances = load_live(cfg, now, refresh=refresh)
        if refresh:
            state.data["basiq_refreshed"] = now.isoformat()
    else:
        txns, balances = load()
        Categorizer(cfg).apply(txns)
    ai, price, change = extras(cfg, state, now, ai_enabled)
    msgs = Engine(cfg, state, now, ai=ai, gold_price=price, gold_change=change).run(txns, balances)
    for m in msgs:
        notifier.send(m)
    state.save(now.date())
    return len(txns), len(msgs)


def answer_update(update: dict, cfg: Config, tg, now: datetime, state: State | None = None, load=None,
                  ai_enabled: bool = True) -> bool:
    """Reply to one Telegram update. Returns True if a reply was sent.
    Messages from chats or people not on the household's list are ignored."""
    msg = update.get("message") or {}
    chat = msg.get("chat") or {}
    text = msg.get("text")
    if not text or not tg.allowed(chat.get("id"), (msg.get("from") or {}).get("id")):
        return False
    cache: dict = {}

    def loader():
        if "data" not in cache:
            if load:
                txns, balances = load()
                Categorizer(cfg).apply(txns)
                cache["data"] = (txns, balances)
            else:
                cache["data"] = load_live(cfg, now, refresh=False)
        return cache["data"]

    ai, price, change = extras(cfg, state, now, ai_enabled)
    ctx = Context(cfg=cfg, now=now, load=loader, ai=ai, gold_price=price, gold_change=change)
    reply = handle(text, ctx, private=chat.get("type") == "private")
    if not reply:
        return False
    tg.send_to(chat["id"], reply)
    return True
