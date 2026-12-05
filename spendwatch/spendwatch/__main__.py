"""Command line entry point: ``python -m spendwatch <command>``.

Commands
  run              fetch recent transactions, send any alerts that are due
  report           category totals per month from CSV exports (no sending)
  backtest         replay past CSV data day by day and print the alerts that would have fired
  poll             answer Telegram messages (commands and /ask questions)
  ask              ask the money bot a question from the command line
  facts            print the money snapshot the bot and AI work from
  telegram-setup   find the chat id of your Telegram group
  telegram-test    send a test message
  telegram-webhook point the bot at the Firebase function (or show / remove it)
  import-csv       load a bank CSV export into the local upload store (source = "upload")
  basiq-connect    create the Open Banking user and print the bank consent link
  basiq-accounts   list the accounts Open Banking can see (to fill in the config)
"""

from __future__ import annotations

import argparse
import os
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from . import config as config_mod
from .categorize import DISCRETIONARY, Categorizer, label
from .engine import Engine
from .notify import Console, Telegram
from .sources import csvfiles
from .state import State


def _now(cfg, override: str | None) -> datetime:
    tz = ZoneInfo(cfg.timezone)
    if override:
        dt = datetime.fromisoformat(override)
        return dt if dt.tzinfo else dt.replace(tzinfo=tz)
    return datetime.now(tz)


def _store(args):
    from .sources.store import DEFAULT_PATH, LocalStore

    return LocalStore(getattr(args, "store", None) or os.environ.get("SPENDWATCH_STORE", DEFAULT_PATH))


def _load_txns(cfg, args, since: date, today: date):
    if getattr(args, "csv", None):
        txns = csvfiles.read_many(args.csv)
        return [t for t in txns if t.date >= since], _csv_balances(args)
    if cfg.source == "upload":
        from .sources import store

        return store.load(cfg, since, _store(args), today=today)
    from .sources import basiq

    return basiq.fetch(cfg, since)


def _csv_balances(args) -> dict[str, float]:
    """Balances given on the command line for offline testing: --balance account=amount."""
    out = {}
    for item in getattr(args, "balance", None) or []:
        k, _, v = item.partition("=")
        out[k.strip()] = float(v)
    return out


def load(cfg, args, now):
    today = now.date()
    since = min(today - timedelta(days=cfg.lookback_days), today.replace(day=1) - timedelta(days=7))
    txns, balances = _load_txns(cfg, args, since, today)
    txns = [t for t in txns if t.date <= today]  # matters when replaying history with --now
    Categorizer(cfg).apply(txns)
    return txns, balances


def _extras(cfg, state, now, args):
    from . import prices
    from .ai import AI

    ai = AI(cfg)
    if getattr(args, "no_ai", False):
        ai.enabled = False
    price, _src = prices.gold_price(cfg, state, now.date())
    change = prices.gold_change_this_month(state, now.date(), price)
    return ai, price, change


def cmd_run(args) -> int:
    from . import service

    cfg = config_mod.load(args.config)
    now = _now(cfg, args.now)
    state = State(args.state)
    notifier = Console() if args.dry_run else Telegram()
    load_fn = (lambda: load(cfg, args, now)) if args.csv else None
    checked, sent = service.run_checks(cfg, state, now, notifier, load=load_fn, ai_enabled=not args.no_ai,
                                       store=_store(args) if cfg.source == "upload" else None)
    # Logs may be public: print counts only, never amounts or merchants.
    print(f"spendwatch: {checked} transactions checked, {sent} message(s) sent", file=sys.stderr)
    return 0


def _context(args):
    from .bot import Context

    cfg = config_mod.load(args.config)
    now = _now(cfg, getattr(args, "now", None))
    state = State(getattr(args, "state", None))
    ai, price, change = _extras(cfg, state, now, args)
    cache = {}

    def loader():
        if "data" not in cache:
            cache["data"] = load(cfg, args, now)
        return cache["data"]

    return Context(cfg=cfg, now=now, load=loader, ai=ai, gold_price=price, gold_change=change), state


def cmd_ask(args) -> int:
    from .bot import handle

    ctx, _ = _context(args)
    print(handle(" ".join(args.text), ctx, private=True))
    return 0


def cmd_facts(args) -> int:
    import json

    from . import facts

    ctx, _ = _context(args)
    txns, balances = ctx.load()
    print(json.dumps(facts.build(ctx.cfg, txns, balances, ctx.now, ctx.gold_price, ctx.gold_change), indent=1))
    return 0


def cmd_poll(args) -> int:
    """Answer Telegram messages. --once handles what is waiting and exits (for a scheduler);
    without it, it keeps long-polling (for a computer that stays on)."""
    import time

    from . import service

    tg = Telegram()
    state = State(args.state)
    answered = 0
    while True:
        offset = state.data.get("telegram_offset")
        try:
            updates = tg.updates(offset, wait=0 if args.once else 25)
        except Exception as e:  # network blip: wait and retry
            print(f"spendwatch: telegram poll failed ({type(e).__name__})", file=sys.stderr)
            if args.once:
                return 1
            time.sleep(10)
            continue
        cfg = config_mod.load(args.config)
        for u in updates:
            state.data["telegram_offset"] = u["update_id"] + 1
            now = _now(cfg, getattr(args, "now", None))
            load_fn = (lambda: load(cfg, args, now)) if args.csv else None
            store = _store(args) if cfg.source == "upload" else None
            if service.answer_update(u, cfg, tg, now, state=state, load=load_fn, ai_enabled=not args.no_ai, store=store):
                answered += 1
        state.save(_now(config_mod.load(args.config), None).date())
        if args.once:
            print(f"spendwatch: {answered} message(s) answered", file=sys.stderr)
            return 0


def cmd_report(args) -> int:
    cfg = config_mod.load(args.config) if (args.config or os.environ.get("SPENDWATCH_CONFIG") or config_mod.DEFAULT_PATH.exists()) else config_mod.Config()
    txns = Categorizer(cfg).apply(csvfiles.read_many(args.csv))
    start = date.fromisoformat(args.start) if args.start else min(t.date for t in txns)
    end = date.fromisoformat(args.end) if args.end else max(t.date for t in txns)
    txns = [t for t in txns if start <= t.date <= end and not t.internal and t.spend > 0]
    months = max(((end.year - start.year) * 12 + end.month - start.month + 1), 1)
    by = defaultdict(float)
    for t in txns:
        by[t.category] += t.spend
    total = sum(by.values())
    print(f"Spending {start} to {end} ({months} month(s)), average per month:")
    for cat, v in sorted(by.items(), key=lambda kv: -kv[1]):
        flag = " *" if cat in DISCRETIONARY else ""
        print(f"  {v / months:>9,.0f}  {label(cat)}{flag}")
    print(f"  {total / months:>9,.0f}  TOTAL   (* = everyday discretionary)")
    if args.show_other:
        print("\nUncategorised ('Other'):")
        for t in sorted((t for t in txns if t.category == "other"), key=lambda t: -t.spend)[:40]:
            print(f"  {t.date}  {t.spend:>8,.2f}  {t.text[:70]}")
    return 0


def cmd_backtest(args) -> int:
    cfg = config_mod.load(args.config)
    tz = ZoneInfo(cfg.timezone)
    txns = Categorizer(cfg).apply(csvfiles.read_many(args.csv))
    start, end = date.fromisoformat(args.start), date.fromisoformat(args.end)
    state = State(None)
    day = start
    while day <= end:
        for hour in (8, 12, 18, 20):
            now = datetime(day.year, day.month, day.day, hour, tzinfo=tz)
            visible = [t for t in txns if t.date <= day]
            for m in Engine(cfg, state, now).run(visible):
                print(f"[{now:%a %d %b %H:%M}] {m}\n")
            state.data["initialized"] = True
        day += timedelta(days=1)
    return 0


def cmd_import_csv(args) -> int:
    """Load one bank export into the local upload store (for testing and backfilling history)."""
    from . import bot

    cfg = config_mod.load(args.config)
    store = _store(args)
    path = Path(args.file)
    text = csvfiles.decode(path.read_bytes())
    probe = csvfiles.read_text(text, "?")
    if not probe:
        print(f"No transactions found in {path.name}.")
        return 1
    if args.account:
        account = bot.resolve_account(cfg, args.account)
        if not account:
            names = ", ".join(n for a in cfg.accounts for n in [a.key, *a.aliases])
            print(f"Unknown account {args.account!r}. Use one of: {names}")
            return 1
    else:
        account = bot.detect_account(cfg, "", path.name, text, probe, stored=store.transactions)
        if not account:
            print("Couldn't tell which account this file is from. Add --account (a key or alias from the config).")
            return 1
    result = store.add(account, csvfiles.read_text(text, account), _now(cfg, args.now).date())
    span = f" ({result.first} to {result.last})" if result.new else ""
    # Counts only, never amounts.
    print(f"{account}: {len(result.new)} new transaction(s){span}, {result.rows - len(result.new)} already stored "
          f"-> {store.path}")
    return 0


def cmd_telegram_setup(args) -> int:
    tg = Telegram(require_chat=False)
    chats = tg.recent_chats()
    if not chats:
        print("No chats found. Add the bot to your group, send a message in the group, then run this again.")
        return 1
    for cid, name in chats:
        print(f"{cid}\t{name}")
    print("\nPut the group's id (it starts with -) in the TELEGRAM_CHAT_ID secret.")
    return 0


def cmd_telegram_webhook(args) -> int:
    """Point the bot at the Firebase function (instant replies), show its status, or remove it."""
    tg = Telegram(require_chat=False)
    if args.delete:
        tg._post("deleteWebhook", {})
        print("Webhook removed. The bot can be polled again with `poll`.")
        return 0
    if args.url:
        secret = os.environ.get("TELEGRAM_WEBHOOK_SECRET", "")
        if not secret:
            print("Set TELEGRAM_WEBHOOK_SECRET first (the same value as the Firebase secret).")
            return 1
        tg._post("setWebhook", {"url": args.url, "secret_token": secret, "allowed_updates": ["message"],
                                "drop_pending_updates": True})
        print("Webhook set.")
    info = tg._post("getWebhookInfo", {}).get("result", {})
    print(f"url: {info.get('url') or '(none)'}")
    print(f"pending messages: {info.get('pending_update_count', 0)}")
    if info.get("last_error_message"):
        print(f"last error: {info['last_error_message']}")
    return 0


def cmd_telegram_test(args) -> int:
    Telegram().send("✅ SpendWatch test message. Alerts will arrive in this chat.")
    print("sent")
    return 0


def cmd_basiq_accounts(args) -> int:
    """List the accounts Open Banking can see, to fill in `match` in the config."""
    from .sources.basiq import Basiq, map_accounts

    cfg = config_mod.load(args.config) if (args.config or os.environ.get("SPENDWATCH_CONFIG") or config_mod.DEFAULT_PATH.exists()) else config_mod.Config()
    accts = Basiq().accounts()
    keys = map_accounts(cfg, accts)
    for a in accts:
        number = str(a.get("accountNo", ""))
        product = ((a.get("class") or {}).get("product")) or ""
        key = keys.get(a["id"], "")
        mapped = key if cfg.account(key) else "(not in config yet)"
        print(f"{a.get('institution', '')[:12]:12}  ...{number[-4:]:4}  {a.get('name', '')[:28]:28}  {product[:20]:20}  -> {mapped}")
    print("\nPut the last 4+ digits of each account number in `match` under [accounts.*] in config.toml.")
    return 0


def cmd_basiq_connect(args) -> int:
    from .sources.basiq import Basiq

    client = Basiq()
    user_id = args.user_id or os.environ.get("BASIQ_USER_ID") or client.create_user(args.email, args.mobile or "")
    print(f"BASIQ_USER_ID={user_id}   (save this as a secret)")
    print("Open this link on your phone to connect CommBank, then run again to connect NAB:")
    print(client.consent_link(user_id))
    return 0


def main(argv=None) -> int:
    # Messages contain emoji; Windows consoles and pipes may default to a code page without them.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    p = argparse.ArgumentParser(prog="spendwatch", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--config", help="path to config.toml (default: SPENDWATCH_CONFIG env or ./config.toml)")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="check for alerts and send them")
    r.add_argument("--dry-run", action="store_true", help="print messages instead of sending")
    r.add_argument("--csv", action="append", help="read CSV exports instead of Open Banking (path:account_key)")
    r.add_argument("--balance", action="append", help="with --csv: an account balance for testing (account=amount)")
    r.add_argument("--state", default=os.environ.get("SPENDWATCH_STATE", ".state/state.json"))
    r.add_argument("--now", help="pretend it is this local time (ISO), for testing")
    r.add_argument("--no-ai", action="store_true", help="don't call the AI model")
    r.add_argument("--store", help="upload store file (source = \"upload\"; default .state/txns.json)")
    r.set_defaults(fn=cmd_run)

    def data_args(sp):
        sp.add_argument("--csv", action="append", help="read CSV exports instead of Open Banking (path:account_key)")
        sp.add_argument("--balance", action="append", help="with --csv: an account balance for testing (account=amount)")
        sp.add_argument("--state", default=os.environ.get("SPENDWATCH_STATE", ".state/state.json"))
        sp.add_argument("--now", help="pretend it is this local time (ISO), for testing")
        sp.add_argument("--no-ai", action="store_true", help="don't call the AI model")
        sp.add_argument("--store", help="upload store file (source = \"upload\"; default .state/txns.json)")

    a = sub.add_parser("ask", help="ask the money bot a question, e.g. ask /safe or ask how are groceries going?")
    a.add_argument("text", nargs="+")
    data_args(a)
    a.set_defaults(fn=cmd_ask)

    fa = sub.add_parser("facts", help="print the money snapshot as JSON")
    data_args(fa)
    fa.set_defaults(fn=cmd_facts)

    po = sub.add_parser("poll", help="answer Telegram messages")
    po.add_argument("--once", action="store_true", help="answer waiting messages and exit")
    data_args(po)
    po.set_defaults(fn=cmd_poll)

    rp = sub.add_parser("report", help="monthly averages by category from CSV exports")
    rp.add_argument("--csv", action="append", required=True)
    rp.add_argument("--start")
    rp.add_argument("--end")
    rp.add_argument("--show-other", action="store_true")
    rp.set_defaults(fn=cmd_report)

    bt = sub.add_parser("backtest", help="replay CSV history and print the alerts that would have fired")
    bt.add_argument("--csv", action="append", required=True)
    bt.add_argument("--start", required=True)
    bt.add_argument("--end", required=True)
    bt.set_defaults(fn=cmd_backtest)

    ic = sub.add_parser("import-csv", help="load a bank CSV export into the local upload store")
    ic.add_argument("file", help="the CSV export from NetBank or NAB internet banking")
    ic.add_argument("--account", help="account key or alias, e.g. joint (default: work it out from the file)")
    ic.add_argument("--store", help="store file (default: SPENDWATCH_STORE or .state/txns.json)")
    ic.add_argument("--now", help="pretend it is this local time (ISO), for testing")
    ic.set_defaults(fn=cmd_import_csv)

    sub.add_parser("telegram-setup", help="list chats the bot can see, to find the group chat id").set_defaults(fn=cmd_telegram_setup)
    sub.add_parser("telegram-test", help="send a test message").set_defaults(fn=cmd_telegram_test)

    wh = sub.add_parser("telegram-webhook", help="send Telegram messages to a webhook URL (Firebase), or show/remove it")
    wh.add_argument("--url", help="the telegram function's URL from `firebase deploy`")
    wh.add_argument("--delete", action="store_true", help="remove the webhook")
    wh.set_defaults(fn=cmd_telegram_webhook)

    sub.add_parser("basiq-accounts", help="list the accounts Open Banking can see").set_defaults(fn=cmd_basiq_accounts)

    bq = sub.add_parser("basiq-connect", help="create the Basiq user and print the bank consent link")
    bq.add_argument("--email", help="email for the new Basiq user (only needed the first time)")
    bq.add_argument("--mobile", help="mobile number, +61…")
    bq.add_argument("--user-id", help="existing Basiq user id")
    bq.set_defaults(fn=cmd_basiq_connect)

    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
