import os
import textwrap
import tomllib
import unittest
from datetime import date, datetime
from types import SimpleNamespace
from unittest import mock
from zoneinfo import ZoneInfo

from spendwatch import config as config_mod
from spendwatch import money, prices
from spendwatch.ai import AI
from spendwatch.bot import Context, handle
from spendwatch.categorize import Categorizer
from spendwatch.engine import Engine
from spendwatch.models import Transaction
from spendwatch.notify import Telegram
from spendwatch.recurring import Recurring
from spendwatch.sources.csvfiles import purchase_date
from spendwatch.state import State

TZ = ZoneInfo("Australia/Sydney")

CONFIG = textwrap.dedent(
    """
    [accounts.joint]
    kind = "everyday"
    [accounts.card]
    kind = "credit_card"
    [accounts.saver]
    kind = "savings"

    [budgets.groceries]
    period = "week"
    limit = 175
    [budgets.eating_out]
    period = "week"
    limit = 90

    [savings]
    monthly_target = 4000
    house_goal = 100000
    house_goal_date = "2027-12-31"

    [[income]]
    name = "Weekly pay"
    amount = 1750
    every = "week"
    weekday = "thu"

    [[income]]
    name = "Monthly pay"
    amount = 5000
    every = "month"
    day = 13

    [[bills]]
    name = "Rent"
    amount = 560
    every = "week"
    weekday = "mon"

    [[bills]]
    name = "Car loan"
    amount = 300
    every = "week"
    weekday = "tue"

    [[bills]]
    name = "Gym"
    amount = 75
    every = "fortnight"
    anchor = "2026-12-02"

    [safe_to_spend]
    buffer = 300
    days = ["mon"]
    hour = 8

    [pots]
    emergency_fund = 15000

    [invest]
    review_day = 15
    review_hour = 19
    split = { "Gold" = 0.6, "ETF" = 0.4 }

    [holdings]
    gold_grams = 10

    [[trips]]
    name = "NZ"
    start = "2027-02-17"
    end = "2027-02-28"
    budget = 3500
    still_to_pay = 1000
    """
)

_n = 0


def tx(d, amount, desc, account="joint"):
    global _n
    _n += 1
    return Transaction(id=str(_n), date=date.fromisoformat(d), amount=amount, description=desc, account=account)


class Base(unittest.TestCase):
    def setUp(self):
        self.cfg = config_mod.parse(tomllib.loads(CONFIG))
        self.cat = Categorizer(self.cfg)


class RecurringTests(unittest.TestCase):
    def test_week_fortnight_month(self):
        rent = Recurring("Rent", 560, "week", weekday=0)
        self.assertEqual(len(rent.between(date(2026, 12, 1), date(2026, 12, 31))), 4)
        gym = Recurring("Gym", 75, "fortnight", anchor=date(2026, 12, 2))
        self.assertEqual(gym.between(date(2026, 12, 1), date(2026, 12, 31)), [date(2026, 12, 2), date(2026, 12, 16), date(2026, 12, 30)])
        pay = Recurring("Pay", 5000, "month", day=31)
        self.assertEqual(pay.between(date(2027, 2, 1), date(2027, 2, 28)), [date(2027, 2, 28)])
        self.assertEqual(pay.next_after(date(2027, 1, 31)), date(2027, 2, 28))

    def test_monthly_amount(self):
        self.assertAlmostEqual(Recurring("Rent", 560, "week").monthly_amount(), 2426.67, places=2)


class SafeToSpendTests(Base):
    def test_bills_until_next_payday(self):
        # Monday 7 Dec 2026; next pay is Thursday 10 Dec
        txns = self.cat.apply([tx("2026-12-07", -560, "Transfer to other Bank NetBank")])
        s = money.safe_to_spend(self.cfg, txns, {"joint": 2000, "card": -150}, date(2026, 12, 7))
        self.assertEqual(s.next_payday, date(2026, 12, 10))
        self.assertEqual([b.name for b in s.bills], ["Car loan"])  # today's rent already went out
        self.assertEqual(s.card_owing, 150)
        # savings: 4000 still to move, 3 of 25 days left in the month
        self.assertAlmostEqual(s.savings_due, round(4000 * 3 / 25, 2))
        self.assertEqual(s.amount, round(2000 - 300 - s.savings_due - 150 - 300, 2))
        self.assertEqual(s.per_day, round(s.amount / 3, 2))

    def test_rent_due_today_counts_if_not_paid(self):
        s = money.safe_to_spend(self.cfg, [], {"joint": 2000}, date(2026, 12, 7))
        self.assertIn("Rent", [b.name for b in s.bills])

    def test_no_balances_means_budgets_only(self):
        s = money.safe_to_spend(self.cfg, [], {}, date(2026, 12, 7))
        self.assertIsNone(s.amount)


class PotsTests(Base):
    def test_nothing_to_invest_while_behind_schedule(self):
        p = money.pots(self.cfg, [], {"saver": 60000}, date(2026, 12, 15))
        # 12 months left × $4,000 → $52,000 needed now; after $15k emergency and $4.5k trip there's $40.5k
        self.assertEqual(p.trips, 4500)
        self.assertEqual(p.house_available, 40500)
        self.assertEqual(p.house_required_now, 52000)
        self.assertEqual(p.free_to_invest, 0)
        self.assertIn("behind schedule", p.reason)
        self.assertEqual(p.behind_by, 11500)

    def test_extra_saving_above_target_is_free_when_on_schedule(self):
        txns = self.cat.apply([tx("2026-12-14", 4600, "Transfer from xx1234", account="saver")])
        p = money.pots(self.cfg, txns, {"saver": 75000}, date(2026, 12, 15))
        self.assertEqual(p.free_to_invest, 600)
        self.assertEqual(p.split, {"Gold": 360, "ETF": 240})

    def test_money_beyond_full_goal_is_free(self):
        p = money.pots(self.cfg, [], {"saver": 125000}, date(2026, 12, 15))
        self.assertEqual(p.free_to_invest, 125000 - 15000 - 4500 - 100000)

    def test_lump_sum_is_not_monthly_saving(self):
        txns = self.cat.apply([tx("2026-12-03", 15000, "Transfer from xx3333", account="saver")])
        self.assertEqual(money.saved_this_month(self.cfg, txns, date(2026, 12, 15)), 0)


class GoldTests(Base):
    def test_live_price_conversion(self):
        def fetch(url):
            return {"price": 3110.34768} if "gold" in url else {"rates": {"AUD": 1.5}}

        self.assertEqual(prices.gold_aud_per_gram(fetch), 150.0)

    def test_fallbacks(self):
        def broken(url):
            raise OSError("no network")

        self.assertEqual(prices.gold_price(self.cfg, fetch=broken), (None, ""))
        self.cfg.gold_price_per_gram = 140
        self.assertEqual(prices.gold_price(self.cfg, fetch=broken), (140, "manual"))


class FakeClient:
    def __init__(self, text="You have $95 left for groceries.", stop="end_turn"):
        self.calls = []
        self.text, self.stop = text, stop
        self.messages = self

    def create(self, **kw):
        self.calls.append(kw)
        return SimpleNamespace(stop_reason=self.stop, content=[SimpleNamespace(type="text", text=self.text)])


def ctx_for(cfg, txns, balances, now="2026-12-07T09:00", ai=None, gold=150.0):
    cat = Categorizer(cfg)
    cat.apply(txns)
    return Context(cfg=cfg, now=datetime.fromisoformat(now).replace(tzinfo=TZ), load=lambda: (txns, balances), ai=ai, gold_price=gold)


class BotTests(Base):
    def test_commands(self):
        ctx = ctx_for(self.cfg, [tx("2026-12-07", -40, "COLES 1234")], {"joint": 3000, "saver": 60000})
        self.assertIn("Safe to spend until Thu 10 Dec", handle("/safe", ctx))
        self.assertIn("Groceries: $135 left this week", handle("/budget", ctx))
        inv = handle("/invest", ctx)
        self.assertIn("Free to invest: $0", inv)
        self.assertIn("Gold: 10 g held, worth $1,500", inv)
        self.assertIn("Rent $560", handle("/bills", ctx))
        self.assertIn("NZ", handle("/trips", ctx))
        self.assertIn("/safe", handle("/help@MyBot", ctx))

    def test_group_chatter_is_ignored(self):
        ctx = ctx_for(self.cfg, [], {})
        self.assertIsNone(handle("see you at 6", ctx, private=False))

    def test_ask_uses_ai_with_facts_and_falls_back(self):
        fake = FakeClient()
        ai = AI(self.cfg, client=fake)
        ctx = ctx_for(self.cfg, [tx("2026-12-07", -80, "COLES 1234")], {"joint": 3000}, ai=ai)
        self.assertEqual(handle("/ask how are groceries?", ctx), "You have $95 left for groceries.")
        call = fake.calls[0]
        self.assertEqual(call["model"], "claude-haiku-5-5")
        self.assertIn('"left": 95.0', call["messages"][0]["content"])
        self.assertIn("Use only the numbers", call["system"])
        # a private message without a command is a question too
        self.assertEqual(handle("can we eat out tonight?", ctx), "You have $95 left for groceries.")
        # refusal → friendly fallback, not an empty reply
        ai_refuse = AI(self.cfg, client=FakeClient(stop="refusal"))
        ctx.ai = ai_refuse
        self.assertIn("couldn't reach the AI", handle("/ask anything", ctx))

    def test_ask_without_key(self):
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": ""}):
            ctx = ctx_for(self.cfg, [], {}, ai=AI(self.cfg))
            self.assertIn("isn't set up", handle("/ask hi", ctx))


class ScheduleTests(Base):
    def test_safe_message_monday_morning_and_invest_review(self):
        st = State(None)
        st.data["initialized"] = True
        txns = self.cat.apply([tx("2026-12-07", -30, "COLES 1234")])
        msgs = Engine(self.cfg, st, datetime(2026, 12, 7, 8, 30, tzinfo=TZ)).run(txns, {"joint": 3000, "saver": 60000})
        self.assertTrue(any("Safe to spend" in m for m in msgs), msgs)
        msgs = Engine(self.cfg, st, datetime(2026, 12, 7, 10, 30, tzinfo=TZ)).run(txns, {"joint": 3000})
        self.assertFalse(any("Safe to spend" in m for m in msgs))
        msgs = Engine(self.cfg, st, datetime(2026, 12, 15, 19, 5, tzinfo=TZ)).run(txns, {"saver": 60000})
        self.assertTrue(any("Monthly money review" in m for m in msgs), msgs)

    def test_weekly_summary_gets_ai_tip(self):
        st = State(None)
        st.data["initialized"] = True
        ai = AI(self.cfg, client=FakeClient(text="Plan one big shop this week."))
        msgs = Engine(self.cfg, st, datetime(2026, 12, 13, 19, 30, tzinfo=TZ), ai=ai).run([], {})
        summary = next(m for m in msgs if "Weekly money check" in m)
        self.assertIn("💡 Plan one big shop this week.", summary)


class MiscTests(unittest.TestCase):
    def test_purchase_date(self):
        self.assertEqual(purchase_date(date(2026, 10, 26), "V5069 25/10 COLES 0862"), date(2026, 10, 25))
        self.assertEqual(purchase_date(date(2026, 1, 2), "POS 30/12 SHOP"), date(2025, 12, 30))
        self.assertEqual(purchase_date(date(2025, 11, 11), "KMART | Value Date: 07/11/2025"), date(2025, 11, 7))
        self.assertEqual(purchase_date(date(2026, 10, 26), "Transfer to xx1234"), date(2026, 10, 26))

    def test_only_household_gets_answers(self):
        with mock.patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "x", "TELEGRAM_CHAT_ID": "-100", "TELEGRAM_ALLOWED_USERS": "111,222"}):
            tg = Telegram()
            self.assertTrue(tg.allowed(-100))
            self.assertTrue(tg.allowed(111, 111))
            self.assertFalse(tg.allowed(999, 999))


if __name__ == "__main__":
    unittest.main()
