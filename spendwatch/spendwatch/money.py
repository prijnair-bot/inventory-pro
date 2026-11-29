"""The household's money position: what is safe to spend, and what (if anything)
is free to invest.

All arithmetic lives here, in plain code. The AI layer only explains these
numbers; it never calculates them.
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass, field
from datetime import date, timedelta

from .config import Config
from .models import Transaction


def month_end(d: date) -> date:
    return d.replace(day=calendar.monthrange(d.year, d.month)[1])


def months_between(a: date, b: date) -> int:
    """Whole months from a to b (0 if b is in the same month or earlier)."""
    return max((b.year - a.year) * 12 + b.month - a.month, 0)


def saved_this_month(cfg: Config, txns: list[Transaction], today: date) -> float:
    """Net money moved into savings accounts this month, leaving out one-off lump sums."""
    savings = cfg.accounts_of("savings")
    start = today.replace(day=1)
    return sum(
        t.amount for t in txns if t.account in savings and start <= t.date <= today and t.amount < cfg.one_off_above
    )


def trip_spent(cfg: Config, txns: list[Transaction], trip) -> float:
    from .engine import TRIP_CATS

    return sum(
        t.spend for t in txns if trip.start <= t.date <= trip.end and t.category in TRIP_CATS and not t.internal
    )


# ---------------------------------------------------------------- safe to spend
@dataclass
class BillDue:
    name: str
    on: date
    amount: float


@dataclass
class SafeToSpend:
    today: date
    next_payday: date | None
    payday_name: str
    days_to_payday: int
    cash: float | None  # balance of everyday accounts (None without live balances)
    bills: list[BillDue] = field(default_factory=list)
    savings_due: float = 0.0
    card_owing: float = 0.0
    buffer: float = 0.0

    @property
    def bills_total(self) -> float:
        return round(sum(b.amount for b in self.bills), 2)

    @property
    def amount(self) -> float | None:
        if self.cash is None:
            return None
        return round(self.cash - self.bills_total - self.savings_due - self.card_owing - self.buffer, 2)

    @property
    def per_day(self) -> float | None:
        if self.amount is None:
            return None
        return round(max(self.amount, 0) / max(self.days_to_payday, 1), 2)


def _already_paid(bill_amount: float, txns: list[Transaction], on: date) -> bool:
    return any(t.date == on and abs(t.spend - bill_amount) <= 1.0 for t in txns)


def safe_to_spend(cfg: Config, txns: list[Transaction], balances: dict[str, float], today: date) -> SafeToSpend:
    paydays = [(inc.next_after(today - timedelta(days=0)), inc.name) for inc in cfg.incomes]
    paydays = [(d, n) for d, n in paydays if d]
    if paydays:
        next_pay, pay_name = min(paydays)
    else:
        next_pay, pay_name = None, ""
    horizon = (next_pay - timedelta(days=1)) if next_pay else today + timedelta(days=6)

    bills: list[BillDue] = []
    for b in cfg.bills:
        for d in b.between(today, horizon):
            if d == today and _already_paid(b.amount, txns, today):
                continue
            bills.append(BillDue(b.name, d, b.amount))
    bills.sort(key=lambda x: x.on)

    # Savings still to move this month, spread over the pay periods left in the month.
    remaining = max(cfg.monthly_savings_target - saved_this_month(cfg, txns, today), 0)
    days_left = (month_end(today) - today).days + 1
    span = ((next_pay or horizon) - today).days if next_pay else 7
    savings_due = round(remaining * min(1.0, span / max(days_left, 1)), 2) if remaining else 0.0

    spend_accounts = set(cfg.spend_accounts) or cfg.accounts_of("everyday")
    have = [k for k in spend_accounts if k in balances]
    cash = round(sum(balances[k] for k in have), 2) if have else None
    card_owing = round(sum(-min(balances[k], 0) for k in cfg.accounts_of("credit_card") if k in balances), 2)

    return SafeToSpend(
        today=today,
        next_payday=next_pay,
        payday_name=pay_name,
        days_to_payday=(next_pay - today).days if next_pay else 7,
        cash=cash,
        bills=bills,
        savings_due=savings_due,
        card_owing=card_owing,
        buffer=cfg.safe_buffer,
    )


# ----------------------------------------------------------------- pots / invest
@dataclass
class Pots:
    savings_balance: float | None
    emergency: float
    trips: float
    house_goal: float
    house_available: float | None  # savings left for the house after emergency fund and trips
    house_required_now: float  # where the house fund should be today to reach the goal on time
    months_left: int
    saved_this_month: float
    monthly_target: float
    free_to_invest: float
    split: dict[str, float]
    reason: str

    @property
    def behind_by(self) -> float:
        if self.house_available is None:
            return 0.0
        return round(max(self.house_required_now - self.house_available, 0), 2)


def pots(cfg: Config, txns: list[Transaction], balances: dict[str, float], today: date) -> Pots:
    savings_keys = cfg.accounts_of("savings")
    have = [k for k in savings_keys if k in balances]
    balance = round(sum(balances[k] for k in have), 2) if have else None

    trips = 0.0
    for trip in cfg.trips:
        if trip.end < today:
            continue
        spent = trip_spent(cfg, txns, trip) if trip.start <= today else 0.0
        trips += trip.still_to_pay + max(trip.budget - spent, 0)
    trips = round(trips, 2)

    goal = cfg.house_goal
    months_left = months_between(today, cfg.house_goal_date) if cfg.house_goal_date else 0
    required_now = round(max(goal - cfg.monthly_savings_target * months_left, 0), 2)
    saved = round(saved_this_month(cfg, txns, today), 2)

    if balance is None:
        return Pots(None, cfg.emergency_fund, trips, goal, None, required_now, months_left, saved,
                    cfg.monthly_savings_target, 0.0, {}, "No live savings balance yet, so nothing is suggested for investing.")

    available = round(balance - cfg.emergency_fund - trips, 2)
    # Only money beyond the full house goal, or this month's saving above target while on schedule, is free.
    beyond_goal = max(available - goal, 0)
    on_schedule = available >= required_now
    extra_this_month = max(saved - cfg.monthly_savings_target, 0) if on_schedule else 0
    free = round(beyond_goal + extra_this_month, 2) if cfg.invest_enabled else 0.0

    if not cfg.invest_enabled:
        reason = "Investing suggestions are turned off."
    elif free > 0:
        reason = "The emergency fund, trips and house deposit are covered; this is extra."
    elif not on_schedule:
        reason = (
            f"Not yet: the house fund is ${required_now - available:,.0f} behind schedule. "
            "Deposit money stays in cash until the house is bought."
        )
    else:
        reason = "On schedule for the house, but nothing saved above this month's target yet."

    total = sum(cfg.invest_split.values()) or 1
    split = {k: round(free * v / total, 2) for k, v in cfg.invest_split.items()} if free else {}
    return Pots(balance, cfg.emergency_fund, trips, goal, available, required_now, months_left, saved,
                cfg.monthly_savings_target, free, split, reason)
