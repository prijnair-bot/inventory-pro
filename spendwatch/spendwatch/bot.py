"""Answers messages sent to the Telegram bot.

The same handler serves long polling now (`python -m spendwatch poll`) and a
webhook later (e.g. a Firebase Cloud Function).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Callable

from . import facts as facts_mod
from . import money, texts
from .ai import AI
from .config import Config
from .models import Transaction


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
