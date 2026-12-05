"""Answers messages sent to the Telegram bot.

The same handler serves long polling (`python -m spendwatch poll`) and the
Firebase webhook. It also works out which account an uploaded CSV export
belongs to, and words the reply to an upload.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Callable

from . import facts as facts_mod
from . import money, texts
from .ai import AI
from .config import Config
from .models import Transaction
from .sources import csvfiles


@dataclass
class Context:
    cfg: Config
    now: datetime
    load: Callable[[], tuple[list[Transaction], dict[str, float]]]  # categorised transactions, balances
    ai: AI | None = None
    gold_price: float | None = None
    gold_change: float | None = None


def _command(text: str) -> tuple[str, str]:
    text = text.strip()
    if not text.startswith("/"):
        return "", text
    head, _, rest = text.partition(" ")
    return head[1:].split("@")[0].lower(), rest.strip()


def handle(text: str, ctx: Context, private: bool = True) -> str | None:
    """Reply to one message, or None to stay quiet (e.g. chatter in a group)."""
    cmd, rest = _command(text or "")
    if not cmd and not private:
        return None  # in a group, only respond to commands
    if cmd in ("start", "help"):
        return "👋 I'm your SpendWatch money bot.\n\n" + texts.HELP

    txns, balances = ctx.load()
    today = ctx.now.date()
    f = facts_mod.build(ctx.cfg, txns, balances, ctx.now, ctx.gold_price, ctx.gold_change)

    if cmd == "safe":
        return texts.safe_text(money.safe_to_spend(ctx.cfg, txns, balances, today), f)
    if cmd in ("budget", "budgets", "status"):
        s = f["savings"]
        return "\n".join(
            ["🧮 Budgets:"] + texts.budget_lines(f)
            + [f"🏦 Saved this month: {texts.money(s['saved_this_month'])} of {texts.money(s['monthly_target'])}"]
        )
    if cmd == "invest":
        return texts.invest_text(money.pots(ctx.cfg, txns, balances, today), f)
    if cmd == "gold":
        return texts.gold_line(f) or "Gold price isn't available right now."
    if cmd == "bills":
        return texts.bills_text(f)
    if cmd == "trips":
        return texts.trips_text(f)
    if cmd == "ask" or not cmd:
        question = rest
        if not question:
            return "Ask me something after /ask, e.g. /ask how are we going on groceries this week?"
        if ctx.ai and ctx.ai.enabled:
            reply = ctx.ai.answer(question, f)
            if reply:
                return reply
            return "I couldn't reach the AI just now. Try /safe, /budget or /invest."
        return "The AI isn't set up yet (it needs an Anthropic API key). Try /safe, /budget or /invest."
    return "I don't know that command.\n\n" + texts.HELP


# -- CSV uploads ----------------------------------------------------------

EXAMPLE_CAPTIONS = ("joint", "nab", "card")


def _norm(s: str) -> str:
    """Lower case, words separated by single spaces, padded so " joint " matches whole words."""
    return " " + re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip() + " "


def _best(scores: dict[str, tuple]) -> str | None:
    if not scores:
        return None
    top = max(scores.values())
    winners = [k for k, v in scores.items() if v == top]
    return winners[0] if len(winners) == 1 else None


def match_account(cfg: Config, text: str) -> str | None:
    """The account a caption or file name refers to, by account key or alias
    (case-insensitive, whole words). None if nothing matches or it's a tie."""
    hay = _norm(text)
    if not hay.strip():
        return None
    scores = {}
    for acc in cfg.accounts:
        hits = [n for n in [acc.key, *acc.aliases] if _norm(n).strip() and _norm(n) in hay]
        if hits:
            scores[acc.key] = (len(hits), max(len(_norm(n)) for n in hits))
    return _best(scores)


def resolve_account(cfg: Config, name: str) -> str | None:
    """An account key from a key or alias typed on the command line."""
    want = _norm(name)
    for acc in cfg.accounts:
        if want in {_norm(n) for n in [acc.key, *acc.aliases]}:
            return acc.key
    return match_account(cfg, name)


def account_from_number(cfg: Config, text: str) -> str | None:
    """NAB exports carry the account number: match it against each account's `match`."""
    number = csvfiles.nab_account_number(text) if csvfiles.is_nab(text) else ""
    if not number:
        return None
    hits = [a.key for a in cfg.accounts if re.sub(r"\D", "", a.match) and re.sub(r"\D", "", a.match) in number]
    return hits[0] if len(hits) == 1 else None


def account_from_header(cfg: Config, text: str) -> str | None:
    """A NAB export (recognised by its header) belongs to the one account named NAB."""
    if not csvfiles.is_nab(text):
        return None
    nab = [a.key for a in cfg.accounts if " nab " in _norm(" ".join([a.key, a.label, *a.aliases]))]
    return nab[0] if len(nab) == 1 else None


def account_from_history(cfg: Config, txns: list[Transaction],
                         stored: Callable[[str, date, date], list[Transaction]]) -> str | None:
    """The account whose stored transactions overlap this export the most."""
    if not txns:
        return None
    start, end = min(t.date for t in txns), max(t.date for t in txns)

    def sig(t):
        return t.date, round(t.amount, 2), t.description

    mine = {sig(t) for t in txns}
    scores = {}
    for acc in cfg.accounts:
        n = len(mine & {sig(t) for t in stored(acc.key, start, end)})
        if n:
            scores[acc.key] = (n,)
    return _best(scores)


def detect_account(cfg: Config, caption: str, file_name: str, text: str, txns: list[Transaction],
                   stored: Callable[[str, date, date], list[Transaction]] | None = None) -> str | None:
    """Which account an uploaded export is from, in order: the caption; the account number
    in a NAB export; the file name; the NAB header; overlap with transactions already
    stored. None if still unknown."""
    return (
        match_account(cfg, caption)
        or account_from_number(cfg, text)
        or match_account(cfg, re.sub(r"\.csv$", "", file_name or "", flags=re.I))
        or account_from_header(cfg, text)
        or (account_from_history(cfg, txns, stored) if stored else None)
    )


def unknown_account_reply(cfg: Config) -> str:
    names = [a.short_name for a in cfg.accounts if a.aliases][:3] or list(EXAMPLE_CAPTIONS)
    quoted = [f'"{n}"' for n in names]
    such_as = quoted[0] if len(quoted) == 1 else ", ".join(quoted[:-1]) + " or " + quoted[-1]
    return f"🤔 I couldn't tell which account that file is from. Send it again with a caption such as {such_as}."


def upload_reply(cfg: Config, result, facts: dict) -> str:
    """e.g. "✅ Joint everyday: 47 new transactions (2–8 Dec), balance $1,234." and the budget lines."""
    acc = cfg.account(result.account)
    name = acc.label if acc else result.account
    n = len(result.new)
    if n:
        head = f"✅ {name}: {n} new transaction{'s' if n != 1 else ''} ({texts.day_span(result.first, result.last)})"
    else:
        head = f"✅ {name}: no new transactions (all {result.rows} were already saved)"
    if result.balance is not None:
        head += f", balance {texts.money(result.balance)}"
    return "\n".join([head + "."] + texts.budget_lines(facts))
