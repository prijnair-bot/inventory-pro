"""One snapshot of the household's money, as plain data.

Used for Telegram commands and handed to the AI model as the only source of
numbers it may quote.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta

from . import money
from .categorize import DISCRETIONARY, label
from .config import Config
from .engine import period_for
from .models import Transaction


def r2(x):
    return None if x is None else round(float(x), 2)


def build(cfg: Config, txns: list[Transaction], balances: dict[str, float], now: datetime,
          gold_price: float | None = None, gold_change: float | None = None) -> dict:
    today = now.date()
    from .engine import Engine
    from .state import State

    eng = Engine(cfg, State(None), now)

    budgets = []
    for b in cfg.budgets:
        p = period_for(b.period, today)
        used = eng.spent(txns, b.key, p.start, p.end)
        budgets.append({
            "name": b.label, "period": "this week (Mon–Sun)" if b.period == "week" else "this month",
            "limit": r2(b.limit), "spent": r2(used), "left": r2(b.limit - used), "days_left_in_period": p.days_left(today),
        })

    sts = money.safe_to_spend(cfg, txns, balances, today)
    pots = money.pots(cfg, txns, balances, today)

    wk = period_for("week", today)
    week_tx = [t for t in txns if wk.start <= t.date <= today and not t.internal and t.spend > 0]
    by_cat = defaultdict(float)
    by_place = defaultdict(float)
    for t in week_tx:
        by_cat[label(t.category)] += t.spend
        if t.category in DISCRETIONARY:
            by_place[(t.merchant or t.description)[:30].strip()] += t.spend

    upcoming = []
    for b in cfg.bills:
        for d in b.between(today, today + timedelta(days=14)):
            upcoming.append({"name": b.name, "date": d.isoformat(), "amount": r2(b.amount)})
    upcoming.sort(key=lambda x: x["date"])

    trips = []
    for t in cfg.trips:
        if t.end < today:
            continue
        trips.append({
            "name": t.name, "start": t.start.isoformat(), "end": t.end.isoformat(),
            "spending_budget": r2(t.budget), "bookings_still_to_pay": r2(t.still_to_pay),
            "spent_so_far": r2(money.trip_spent(cfg, txns, t)) if t.start <= today else 0.0,
        })

    gold_value = r2(cfg.gold_grams * gold_price) if gold_price and cfg.gold_grams else None
    return {
        "today": today.isoformat(),
        "weekday": today.strftime("%A"),
        "currency": "AUD",
        "safe_to_spend": {
            "amount_until_next_payday": r2(sts.amount),
            "per_day": r2(sts.per_day),
            "next_payday": sts.next_payday.isoformat() if sts.next_payday else None,
            "next_payday_is": sts.payday_name,
            "cash_in_everyday_accounts": r2(sts.cash),
            "bills_before_payday": [{"name": b.name, "date": b.on.isoformat(), "amount": r2(b.amount)} for b in sts.bills],
            "bills_before_payday_total": r2(sts.bills_total),
            "savings_still_to_move_before_payday": r2(sts.savings_due),
            "credit_card_to_pay_off": r2(sts.card_owing),
            "safety_buffer": r2(sts.buffer),
            "note": None if sts.cash is not None else "Live bank balances are not connected, so only budgets are known.",
        },
        "budgets": budgets,
        "spending_this_week_by_category": {k: r2(v) for k, v in sorted(by_cat.items(), key=lambda kv: -kv[1])},
        "biggest_casual_spends_this_week": [{"place": k, "amount": r2(v)} for k, v in sorted(by_place.items(), key=lambda kv: -kv[1])[:5]],
        "bills_next_14_days": upcoming,
        "savings": {
            "house_fund_balance": r2(pots.savings_balance),
            "saved_this_month": r2(pots.saved_this_month),
            "monthly_target": r2(pots.monthly_target),
            "emergency_fund_kept": r2(pots.emergency),
            "trips_set_aside": r2(pots.trips),
            "house_goal": r2(pots.house_goal),
            "house_goal_date": cfg.house_goal_date.isoformat() if cfg.house_goal_date else None,
            "house_fund_after_emergency_and_trips": r2(pots.house_available),
            "house_fund_needed_by_now_to_stay_on_schedule": r2(pots.house_required_now),
            "behind_schedule_by": r2(pots.behind_by),
        },
        "investing": {
            "free_to_invest_now": r2(pots.free_to_invest),
            "suggested_split": pots.split,
            "why": pots.reason,
            "rule": "Only money beyond the emergency fund, trip money and the full house deposit can be invested.",
        },
        "gold": {
            "grams_held": r2(cfg.gold_grams),
            "price_per_gram": r2(gold_price),
            "value_held": gold_value,
            "price_change_this_month_percent": gold_change,
        },
        "other_investments_value": r2(cfg.other_investments),
        "trips": trips,
    }
