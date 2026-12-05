"""The jobs SpendWatch does, independent of where it runs.

- run_checks: load recent transactions, work out which alerts are due, send them.
- answer_update: reply to one Telegram message, or take in a CSV export sent to the chat.

The command line (`python -m spendwatch run` / `poll`) and the Firebase functions
(main.py) both call these.

Transactions come from Open Banking (`[general] source = "basiq"`, the default) or from
CSV exports the household sends to the bot (`source = "upload"`, see sources/store.py).
"""

from __future__ import annotations

import csv
from datetime import datetime, timedelta

from . import bot
from . import facts as facts_mod
from .bot import Context, handle
from .categorize import Categorizer
from .config import Config
from .engine import Engine
from .sources import csvfiles
from .state import State

REFRESH_EVERY_HOURS = 3  # how often to ask Basiq to pull fresh data from the banks
MAX_UPLOAD_BYTES = 5_000_000  # a year of statements is well under 1 MB


def since_date(cfg: Config, now: datetime):
    today = now.date()
    return min(today - timedelta(days=cfg.lookback_days), today.replace(day=1) - timedelta(days=7))


def _store(store=None):
    from .sources import store as store_mod

    return store or store_mod.default_store()


def load_live(cfg: Config, now: datetime, refresh: bool = True, fetch=None, store=None):
    """Categorised transactions and balances from Open Banking, or from the upload store."""
    if fetch is None:
        if cfg.source == "upload":
            from .sources import store as store_mod

            def fetch(cfg, since, refresh=True):
                return store_mod.load(cfg, since, _store(store), today=now.date())
        else:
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


def run_checks(cfg: Config, state: State, now: datetime, notifier, load=None, ai_enabled: bool = True,
               store=None):
    """Returns (transactions checked, messages sent)."""
    uploads = None
    if cfg.source == "upload" and (load is None or store is not None):
        store = _store(store)
        uploads = store.uploads()
    if load is None:
        if cfg.source == "upload":
            txns, balances = load_live(cfg, now, store=store)
        else:
            refresh = should_refresh(state, now)
            txns, balances = load_live(cfg, now, refresh=refresh)
            if refresh:
                state.data["basiq_refreshed"] = now.isoformat()
    else:
        txns, balances = load()
        Categorizer(cfg).apply(txns)
    ai, price, change = extras(cfg, state, now, ai_enabled)
    msgs = Engine(cfg, state, now, ai=ai, gold_price=price, gold_change=change, uploads=uploads).run(txns, balances)
    for m in msgs:
        notifier.send(m)
    state.save(now.date())
    return len(txns), len(msgs)


def is_csv_upload(msg: dict) -> bool:
    doc = msg.get("document") or {}
    return bool(doc.get("file_id")) and str(doc.get("file_name", "")).lower().endswith(".csv")


def answer_update(update: dict, cfg: Config, tg, now: datetime, state: State | None = None, load=None,
                  ai_enabled: bool = True, store=None) -> bool:
    """Reply to one Telegram update. Returns True if a reply was sent.
    Messages from chats or people not on the household's list are ignored."""
    msg = update.get("message") or {}
    chat = msg.get("chat") or {}
    text = msg.get("text")
    upload = is_csv_upload(msg)
    if not (text or upload) or not tg.allowed(chat.get("id"), (msg.get("from") or {}).get("id")):
        return False
    if upload:
        return receive_upload(msg, cfg, tg, now, state=state, store=store, ai_enabled=ai_enabled)
    cache: dict = {}

    def loader():
        if "data" not in cache:
            if load:
                txns, balances = load()
                Categorizer(cfg).apply(txns)
                cache["data"] = (txns, balances)
            else:
                cache["data"] = load_live(cfg, now, refresh=False, store=store)
        return cache["data"]

    ai, price, change = extras(cfg, state, now, ai_enabled)
    ctx = Context(cfg=cfg, now=now, load=loader, ai=ai, gold_price=price, gold_change=change)
    reply = handle(text, ctx, private=chat.get("type") == "private")
    if not reply:
        return False
    tg.send_to(chat["id"], reply)
    return True


def receive_upload(msg: dict, cfg: Config, tg, now: datetime, state: State | None = None, store=None,
                   ai_enabled: bool = True) -> bool:
    """Store a CSV export sent to the chat, reply with what was new, then run the alert
    checks once so any budget alert fires straight away. The caller has already checked
    the chat is allowed. Logs counts only."""
    chat_id = msg["chat"]["id"]
    doc = msg["document"]
    if cfg.source != "upload":
        tg.send_to(chat_id, 'CSV uploads are switched off. Set source = "upload" under [general] in the config to use them.')
        return True
    if (doc.get("file_size") or 0) > MAX_UPLOAD_BYTES:
        tg.send_to(chat_id, "That file is too big to be a bank statement export. Export a shorter date range and send it again.")
        return True
    try:
        raw = tg.download(doc["file_id"])
    except RuntimeError:
        tg.send_to(chat_id, "I couldn't download that file from Telegram. Please send it again.")
        return True
    text = csvfiles.decode(raw)
    try:
        probe = csvfiles.read_text(text, "?")
    except (ValueError, IndexError, KeyError, StopIteration, csv.Error):
        probe = None
    if not probe:
        tg.send_to(chat_id, "I couldn't read any transactions in that file. Export it again as CSV from NetBank or "
                            "NAB internet banking and send it here.")
        return True

    store = _store(store)
    account = bot.detect_account(cfg, msg.get("caption", ""), doc.get("file_name", ""), text, probe,
                                 stored=store.transactions)
    if not account:
        tg.send_to(chat_id, bot.unknown_account_reply(cfg))
        return True

    result = store.add(account, csvfiles.read_text(text, account), now.date())
    print(f"spendwatch: csv upload, {result.rows} rows, {len(result.new)} new")
    txns, balances = load_live(cfg, now, store=store)
    tg.send_to(chat_id, bot.upload_reply(cfg, result, facts_mod.build(cfg, txns, balances, now)))
    if state is not None:
        run_checks(cfg, state, now, tg, ai_enabled=ai_enabled, store=store)
    return True
