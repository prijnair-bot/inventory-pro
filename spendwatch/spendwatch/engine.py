"""Decide which messages to send, given recent transactions and the time now.

The engine is pure: it takes transactions, balances, the config, the alert
state and the current local time, and returns messages. Each run is meant to
be cheap, so it can run every couple of hours from a scheduler.
"""

from __future__ import annotations

import calendar
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from .categorize import COMMITTED, DISCRETIONARY, label
from .config import Budget, Config, Trip
from .models import Transaction
from .state import State

EMOJI = {"groceries": "🛒", "eating_out": "🍽️", "shopping": "🛍️", "overseas": "🌏", "trip": "✈️"}
TRIP_CATS = DISCRETIONARY | {"travel", "transport", "fuel"}

# CSV uploads (source = "upload"): nudge on Sunday afternoon for accounts not sent in a week
UPLOAD_REMINDER_DAY = 6  # Sunday
UPLOAD_REMINDER_HOUR = 15
UPLOAD_EVERY_DAYS = 7


def money(x: float) -> str:
    return f"${x:,.0f}"


def week_start(d: date) -> date:
    return d - timedelta(days=d.weekday())


def month_start(d: date) -> date:
    return d.replace(day=1)


def month_end(d: date) -> date:
    return d.replace(day=calendar.monthrange(d.year, d.month)[1])


@dataclass
class Period:
    start: date
    end: date
    id: str

    def days_left(self, today: date) -> int:
        return max((self.end - today).days, 0)


def period_for(kind: str, today: date) -> Period:
    if kind == "month":
        s = month_start(today)
        return Period(s, month_end(today), s.strftime("%Y-%m"))
    s = week_start(today)
    return Period(s, s + timedelta(days=6), "W" + s.isoformat())


class Engine:
    def __init__(self, cfg: Config, state: State, now: datetime, ai=None, gold_price=None, gold_change=None,
                 uploads: dict[str, date] | None = None):
        self.uploads = uploads  # last CSV upload per account (source = "upload"), None if not tracked
        self.ai = ai
        self.gold_price = gold_price
        self.gold_change = gold_change
        self.cfg = cfg
        self.state = state
        self.now = now
        self.today = now.date()
        self.savings_accounts = cfg.accounts_of("savings")
        self.card_accounts = cfg.accounts_of("credit_card")

    # -- helpers ----------------------------------------------------------
    def trip_for(self, t: Transaction) -> Trip | None:
        for trip in self.cfg.trips:
            if trip.start <= t.date <= trip.end and t.category in TRIP_CATS:
                return trip
        return None

    def bucket(self, t: Transaction) -> str:
        """Budget bucket: trip spending is kept out of the weekly budgets."""
        if self.trip_for(t):
            return "trip"
        return t.category

    def spent(self, txns, bucket: str, start: date, end: date) -> float:
        return sum(t.spend for t in txns if start <= t.date <= end and self.bucket(t) == bucket and not t.internal)

    def savings_this_month(self, txns) -> float:
        """Net money moved into savings this month, leaving out one-off lump sums
        (gifts, money from overseas) so the number reflects the monthly habit."""
        s, e = month_start(self.today), month_end(self.today)
        return sum(
            t.amount
            for t in txns
            if t.account in self.savings_accounts and s <= t.date <= e and t.amount < self.cfg.one_off_above
        )

    @staticmethod
    def tx_key(t: Transaction) -> str:
        # amount + date + account survives a pending transaction turning into a posted one
        return "tx:" + State.fingerprint(t.account, f"{t.amount:.2f}", t.date.isoformat())

    def once(self, key: str) -> bool:
        """True the first time a key is seen; records it."""
        if self.state.sent(key):
            return False
        self.state.mark_sent(key, self.today)
        return True

    # -- main -------------------------------------------------------------
    def run(self, txns: list[Transaction], balances: dict[str, float] | None = None) -> list[str]:
        balances = balances or {}
        txns = [t for t in txns if t.date <= self.today]
        msgs: list[str] = []
        first_run = not self.state.initialized

        if first_run:
            for t in txns:
                self.state.mark_seen(self.tx_key(t), self.today)
            msgs.append("👋 SpendWatch is connected. You'll both get alerts here.\n\n" + self.status_block(txns, balances))
            # don't fire threshold alerts for levels already passed before we started
            for b in self.cfg.budgets:
                p = period_for(b.period, self.today)
                used = self.spent(txns, b.key, p.start, p.end)
                for lvl in b.warn_at:
                    if used >= b.limit * lvl:
                        self.state.mark_sent(f"budget:{b.key}:{p.id}:{lvl}", self.today)
            self.state.mark_sent(f"midweek:{period_for('week', self.today).id}", self.today)
            self.state.mark_sent(f"summary:{period_for('week', self.today).id}", self.today)
            return msgs

        msgs += self.transaction_alerts(txns)
        msgs += self.budget_alerts(txns)
        msgs += self.grocery_trip_alert(txns)
        msgs += self.trip_alerts(txns)
        msgs += self.reminders()
        msgs += self.upload_reminder()
        msgs += self.scheduled(txns, balances)
        return msgs

    # -- alert types ------------------------------------------------------
    def transaction_alerts(self, txns) -> list[str]:
        lines = []
        recent = self.today - timedelta(days=7)
        for t in sorted(txns, key=lambda t: t.date):
            key = self.tx_key(t)
            if self.state.seen(key):
                continue
            self.state.mark_seen(key, self.today)
            if t.date < recent or t.internal or t.amount >= 0:
                continue
            where = t.merchant or t.description[:40]
            if t.category == "bnpl" and self.cfg.bnpl_alert_from and t.date >= self.cfg.bnpl_alert_from:
                lines.append(f"⚠️ {money(t.spend)} to {where}. Amex/Afterpay/Zip were meant to be closed.")
            elif (
                t.account in self.card_accounts
                and self.cfg.card_watch_from
                and t.date >= self.cfg.card_watch_from
                and t.category in self.cfg.card_watch_categories
            ):
                lines.append(f"💳 {label(t.category)} {money(t.spend)} at {where} went on the credit card. Use the debit card instead.")
            elif (
                t.spend >= self.cfg.large_purchase
                and t.category not in COMMITTED | {"rent", "income", "medical"}
                and not self.trip_for(t)  # trip spending is tracked against the trip budget instead
            ):
                lines.append(f"💸 Big purchase: {money(t.spend)} at {where} ({label(t.category)}).")
        if not lines:
            return []
        return ["New spending to know about:\n" + "\n".join(lines)]

    def budget_alerts(self, txns) -> list[str]:
        out = []
        for b in self.cfg.budgets:
            p = period_for(b.period, self.today)
            used = self.spent(txns, b.key, p.start, p.end)
            crossed = [lvl for lvl in sorted(b.warn_at) if used >= b.limit * lvl]
            if not crossed:
                continue
            new = [lvl for lvl in crossed if self.once(f"budget:{b.key}:{p.id}:{lvl}")]
            if not new:
                continue
            out.append(self.budget_line(b, used, p, alert=True))
        return out

    def budget_line(self, b: Budget, used: float, p: Period, alert: bool = False) -> str:
        e = EMOJI.get(b.key, "•")
        span = "this week" if b.period == "week" else "this month"
        pct = used / b.limit * 100 if b.limit else 0
        left = b.limit - used
        days = p.days_left(self.today)
        if left < 0:
            head = "🚨 " if alert else e + " "
            return f"{head}{b.label} is over budget: {money(used)} of {money(b.limit)} {span} (+{money(-left)})."
        tail = f" {money(left)} left for {days} more day{'s' if days != 1 else ''}." if alert else f" ({money(left)} left)"
        return f"{e} {b.label}: {money(used)} of {money(b.limit)} {span} ({pct:.0f}%).{tail}"

    def grocery_trip_alert(self, txns) -> list[str]:
        n = self.cfg.grocery_trip_nudge
        if not n:
            return []
        p = period_for("week", self.today)
        shops = sorted(
            (t for t in txns if p.start <= t.date <= p.end and t.category == "groceries" and t.spend > 0 and not self.trip_for(t)),
            key=lambda t: t.date,
        )
        # several card taps at one shop on one day count as one trip
        trips = sorted({(t.date, (t.merchant or t.description)[:12].upper()) for t in shops})
        count = len(trips)
        if count < n:
            return []
        level = n + ((count - n) // 2) * 2  # nudge at 3, 5, 7…
        if not self.once(f"trips:{p.id}:{level}"):
            return []
        total = sum(t.spend for t in shops)
        return [
            f"🧺 That's grocery trip number {count} this week ({money(total)} so far). "
            "Small top-up shops add up. Can the next one wait for the weekly shop?"
        ]

    def trip_alerts(self, txns) -> list[str]:
        out = []
        for trip in self.cfg.trips:
            if not trip.budget or self.today < trip.start or self.today > trip.end + timedelta(days=7):
                continue
            used = sum(t.spend for t in txns if self.trip_for(t) is trip and not t.internal)
            for lvl in (0.8, 1.0):
                if used >= trip.budget * lvl and self.once(f"trip:{trip.name}:{trip.start}:{lvl}"):
                    word = "over budget" if lvl >= 1 else f"{used / trip.budget * 100:.0f}% of budget"
                    out.append(f"✈️ {trip.name} trip: {money(used)} spent of {money(trip.budget)} ({word}).")
        return out

    def reminders(self) -> list[str]:
        out = []
        for r in self.cfg.reminders:
            if r.on <= self.today <= r.on + timedelta(days=3) and self.once("reminder:" + State.fingerprint(r.on, r.text)):
                out.append(f"⏰ Reminder: {r.text}")
        return out

    def upload_reminder(self) -> list[str]:
        """Once on Sunday afternoon: which accounts (those with aliases) haven't had a CSV
        uploaded in the last week."""
        if self.cfg.source != "upload" or self.uploads is None:
            return []
        if self.today.weekday() != UPLOAD_REMINDER_DAY or self.now.hour < UPLOAD_REMINDER_HOUR:
            return []
        due = [
            a for a in self.cfg.accounts
            if a.aliases and (a.key not in self.uploads or (self.today - self.uploads[a.key]).days >= UPLOAD_EVERY_DAYS)
        ]
        if not due or not self.once(f"upload:{period_for('week', self.today).id}"):
            return []
        return ["📥 Time for this week's statements: " + ", ".join(a.short_name for a in due) + "."]

    def scheduled(self, txns, balances) -> list[str]:
        out = []
        wk = period_for("week", self.today)
        wd, hr = self.today.weekday(), self.now.hour
        if wd == self.cfg.midweek_day and hr >= self.cfg.midweek_hour and self.once(f"midweek:{wk.id}"):
            weekly = [b for b in self.cfg.budgets if b.period == "week"]
            if weekly:
                lines = [self.budget_line(b, self.spent(txns, b.key, wk.start, wk.end), wk) for b in weekly]
                out.append("📊 Midweek check\n" + "\n".join(lines))
        if wd in self.cfg.safe_days and hr >= self.cfg.safe_hour and self.once(f"safe:{self.today}"):
            if self.cfg.incomes or self.cfg.bills or self.cfg.budgets:
                out.append(self.safe_message(txns, balances))
        if wd == self.cfg.summary_day and hr >= self.cfg.summary_hour and self.once(f"summary:{wk.id}"):
            out.append(self.weekly_summary(txns, balances))
        if (
            self.cfg.invest_enabled
            and self.today.day >= self.cfg.invest_review_day
            and (self.today.day > self.cfg.invest_review_day or hr >= self.cfg.invest_review_hour)
            and self.once(f"invest:{self.today:%Y-%m}")
        ):
            out.append(self.invest_message(txns, balances))
        if self.today.day >= self.cfg.savings_check_day and self.cfg.monthly_savings_target:
            if self.once(f"savings:{self.today:%Y-%m}"):
                saved = self.savings_this_month(txns)
                target = self.cfg.monthly_savings_target
                if saved >= target:
                    out.append(f"✅ Savings goal hit: {money(saved)} put away this month (target {money(target)}).")
                else:
                    out.append(
                        f"📉 Savings this month: {money(saved)} of {money(target)}. "
                        f"Move {money(target - saved)} to savings before the month ends to stay on track for the house."
                    )
        return out

    # -- summaries --------------------------------------------------------
    def status_block(self, txns, balances) -> str:
        lines = []
        for b in self.cfg.budgets:
            p = period_for(b.period, self.today)
            lines.append(self.budget_line(b, self.spent(txns, b.key, p.start, p.end), p))
        lines += self.goal_lines(txns, balances)
        return "\n".join(lines)

    def goal_lines(self, txns, balances) -> list[str]:
        lines = []
        if self.cfg.monthly_savings_target:
            lines.append(f"🏦 Saved this month: {money(self.savings_this_month(txns))} of {money(self.cfg.monthly_savings_target)}")
        fund = sum(v for k, v in balances.items() if k in self.savings_accounts)
        if self.cfg.house_goal and fund:
            pct = fund / self.cfg.house_goal * 100
            when = f" by {self.cfg.house_goal_date:%b %Y}" if self.cfg.house_goal_date else ""
            lines.append(f"🏠 House fund: {money(fund)} of {money(self.cfg.house_goal)}{when} ({pct:.0f}%)")
        return lines

    def facts(self, txns, balances) -> dict:
        from . import facts as facts_mod

        return facts_mod.build(self.cfg, txns, balances, self.now, self.gold_price, self.gold_change)

    def safe_message(self, txns, balances) -> str:
        from . import money as money_mod
        from . import texts

        return texts.safe_text(money_mod.safe_to_spend(self.cfg, txns, balances, self.today), self.facts(txns, balances))

    def invest_message(self, txns, balances) -> str:
        from . import money as money_mod
        from . import texts

        return texts.invest_text(money_mod.pots(self.cfg, txns, balances, self.today), self.facts(txns, balances))

    def weekly_summary(self, txns, balances) -> str:
        text = self._weekly_summary(txns, balances)
        if self.ai is not None and getattr(self.ai, "enabled", False) and self.cfg.ai_tip_in_summary:
            tip = self.ai.tip(self.facts(txns, balances))
            if tip:
                text += f"\n💡 {tip}"
        return text

    def _weekly_summary(self, txns, balances) -> str:
        wk = period_for("week", self.today)
        lines = [f"🗓️ Weekly money check ({wk.start:%d %b}–{wk.end:%d %b})"]
        for b in self.cfg.budgets:
            p = period_for(b.period, self.today)
            lines.append(self.budget_line(b, self.spent(txns, b.key, p.start, p.end), p))
        week_tx = [t for t in txns if wk.start <= t.date <= wk.end and not t.internal and t.spend > 0]
        trips = {(t.date, (t.merchant or t.description)[:12].upper()) for t in week_tx if t.category == "groceries"}
        if trips:
            lines.append(f"🧺 Grocery trips: {len(trips)}")
        disc = defaultdict(float)
        for t in week_tx:
            if t.category in DISCRETIONARY - {"groceries"}:
                disc[(t.merchant or t.description)[:28].strip()] += t.spend
        if disc:
            top = sorted(disc.items(), key=lambda kv: -kv[1])[:3]
            lines.append("Biggest casual spends: " + ", ".join(f"{k} {money(v)}" for k, v in top))
        bnpl = sum(t.spend for t in week_tx if t.category == "bnpl")
        if bnpl:
            lines.append(f"💳 Amex/Afterpay/Zip payments this week: {money(bnpl)}")
        total = sum(t.spend for t in week_tx if t.category in DISCRETIONARY)
        lines.append(f"Everyday spending this week: {money(total)}")
        lines += self.goal_lines(txns, balances)
        for trip in self.cfg.trips:
            if trip.start - timedelta(days=30) <= self.today <= trip.end + timedelta(days=7) and trip.budget:
                used = sum(t.spend for t in txns if self.trip_for(t) is trip and not t.internal)
                lines.append(f"✈️ {trip.name}: {money(used)} of {money(trip.budget)}")
        return "\n".join(lines)
