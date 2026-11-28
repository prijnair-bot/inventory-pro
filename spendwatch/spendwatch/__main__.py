"""Command line entry point: ``python -m spendwatch <command>``.

Commands
  run              fetch recent transactions, send any alerts that are due
  report           category totals per month from CSV exports (no sending)
  backtest         replay past CSV data day by day and print the alerts that would have fired
  telegram-setup   find the chat id of your Telegram group
  telegram-test    send a test message
  basiq-connect    create the Open Banking user and print the bank consent link
"""

from __future__ import annotations

import argparse
import os
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta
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


def _load_txns(cfg, args, since: date):
    if args.csv:
        txns = csvfiles.read_many(args.csv)
        bal: dict[str, float] = {}
        # Balance = the latest row of each savings account file, when the export has balances
        return [t for t in txns if t.date >= since], bal
    from .sources import basiq

    return basiq.fetch(cfg, since)


def cmd_run(args) -> int:
    cfg = config_mod.load(args.config)
    now = _now(cfg, args.now)
    today = now.date()
    since = min(today - timedelta(days=cfg.lookback_days), today.replace(day=1) - timedelta(days=7))
    txns, balances = _load_txns(cfg, args, since)
    Categorizer(cfg).apply(txns)
    state = State(args.state)
    engine = Engine(cfg, state, now)
    msgs = engine.run(txns, balances)
    notifier = Console() if args.dry_run else Telegram()
    for m in msgs:
        notifier.send(m)
    state.save(today)
    # Logs may be public (GitHub Actions): print counts only, never amounts or merchants.
    print(f"spendwatch: {len(txns)} transactions checked, {len(msgs)} message(s) sent", file=sys.stderr)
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


def cmd_telegram_test(args) -> int:
    Telegram().send("✅ SpendWatch test message. Alerts will arrive in this chat.")
    print("sent")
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
    p = argparse.ArgumentParser(prog="spendwatch", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--config", help="path to config.toml (default: SPENDWATCH_CONFIG env or ./config.toml)")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="check for alerts and send them")
    r.add_argument("--dry-run", action="store_true", help="print messages instead of sending")
    r.add_argument("--csv", action="append", help="read CSV exports instead of Open Banking (path:account_key)")
    r.add_argument("--state", default=os.environ.get("SPENDWATCH_STATE", ".state/state.json"))
    r.add_argument("--now", help="pretend it is this local time (ISO), for testing")
    r.set_defaults(fn=cmd_run)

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

    sub.add_parser("telegram-setup", help="list chats the bot can see, to find the group chat id").set_defaults(fn=cmd_telegram_setup)
    sub.add_parser("telegram-test", help="send a test message").set_defaults(fn=cmd_telegram_test)

    bq = sub.add_parser("basiq-connect", help="create the Basiq user and print the bank consent link")
    bq.add_argument("--email", help="email for the new Basiq user (only needed the first time)")
    bq.add_argument("--mobile", help="mobile number, +61…")
    bq.add_argument("--user-id", help="existing Basiq user id")
    bq.set_defaults(fn=cmd_basiq_connect)

    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
