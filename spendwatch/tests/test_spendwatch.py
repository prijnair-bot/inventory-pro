import tempfile
import textwrap
import unittest
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from spendwatch import config as config_mod
from spendwatch.categorize import Categorizer
from spendwatch.engine import Engine
from spendwatch.models import Transaction
from spendwatch.sources import csvfiles
from spendwatch.state import State

TZ = ZoneInfo("Australia/Sydney")

CONFIG = textwrap.dedent(
    """
    [accounts.joint]
    label = "Joint"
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
    [budgets.shopping]
    period = "month"
    limit = 300

    [alerts]
    large_purchase = 150
    grocery_trip_nudge = 3
    bnpl_alert_from = "2027-01-01"
    card_watch_from = "2026-12-01"

    [savings]
    monthly_target = 4000

    [rules]
    groceries = ["LOCAL SPICE MART"]
    rent = ["Transfer to other Bank NetBank"]

    [internal_transfers]
    patterns = ["JANE CITIZEN"]

    [[trips]]
    name = "NZ"
    start = "2027-02-10"
    end = "2027-02-20"
    budget = 3500

    [[reminders]]
    on = "2026-12-10"
    text = "Pay Zip"
    """
)

_n = 0


def tx(d, amount, desc, account="joint"):
    global _n
    _n += 1
    return Transaction(id=str(_n), date=date.fromisoformat(d), amount=amount, description=desc, account=account)


def at(s):
    return datetime.fromisoformat(s).replace(tzinfo=TZ)


class Base(unittest.TestCase):
    def setUp(self):
        self.cfg = config_mod.parse(__import__("tomllib").loads(CONFIG))
        self.cat = Categorizer(self.cfg)
        self.state = State(None)
        self.state.data["initialized"] = True

    def run_engine(self, txns, now):
        self.cat.apply(txns)
        return Engine(self.cfg, self.state, at(now)).run(txns)


class CategorizeTests(Base):
    def test_rules(self):
        cases = {
            "COLES 1234 SYDNEY": "groceries",
            "LOCAL SPICE MART PENDLE HILL": "groceries",
            "Uber *Eats Help Uber C Sydney": "eating_out",
            "KMART 4321 SYDNEY": "shopping",
            "Afterpay afterpay.com AU AUS": "bnpl",
            "Direct Debit 000517 AMERICAN EXPRESS": "bnpl",
            "ZIPMONEY* PAYMENT": "bnpl",
            "Remitly Australia": "overseas",
            "Direct Debit 009090 TOYOTA FINANCE": "car_loan",
            "Netflix Com Melbourne": "subscriptions",
            "Transfer to other Bank NetBank 10058953": "rent",
            "Ampol Example": "fuel",
            "Transfer to xx1111 CommBank app": "internal",
            "Fast Transfer from JANE CITIZEN": "internal",
        }
        for desc, want in cases.items():
            amount = 10 if "from" in desc else -10
            self.assertEqual(self.cat.category(tx("2026-12-01", amount, desc)), want, desc)

    def test_income(self):
        self.assertEqual(self.cat.category(tx("2026-12-01", 1750, "Salary ACME PTY")), "income")


class CsvTests(unittest.TestCase):
    def write(self, text):
        f = tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False)
        f.write(text)
        f.close()
        return f.name

    def test_nab(self):
        p = self.write(
            "Date,Amount,Account Number,,Transaction Type,Transaction Details,Balance,Category,Merchant Name,Processed On\n"
            "27 Nov 26,-2.50,1,,EFTPOS DEBIT,POS 27/11 SHOP,30.25,Groceries,Shop,\n"
            "30 Sept 26,-4.99,1,,EFTPOS DEBIT,ALDI STORES,32.75,Groceries,ALDI,\n"
            "09 July 26,250.00,1,,TRANSFER CREDIT,J CITIZEN grocery,60.29,Transfers in,,\n"
        )
        t = csvfiles.read(p, "nab")
        self.assertEqual([x.date for x in t], [date(2026, 11, 27), date(2026, 9, 30), date(2026, 7, 9)])
        self.assertEqual(t[0].hint, "Groceries")

    def test_commbank_netbank(self):
        p = self.write('01/12/2026,"-45.10","COLES 1234 SYDNEY","+1200.00"\n02/12/2026,"-45.10","COLES 1234 SYDNEY","+1154.90"\n')
        t = csvfiles.read(p, "joint")
        self.assertEqual(len(t), 2)
        self.assertNotEqual(t[0].id, t[1].id)
        self.assertEqual(t[0].amount, -45.10)

    def test_commbank_app_header(self):
        p = self.write('"Transaction Date","Description","Amount","Balance"\n"27/11/2026","Remitly Australia","-22","1454.67"\n')
        t = csvfiles.read(p, "wife")
        self.assertEqual(t[0].description, "Remitly Australia")


class EngineTests(Base):
    def test_first_run_sends_welcome_only(self):
        self.state.data["initialized"] = False
        txns = [tx("2026-12-01", -170, "COLES 1234")]
        msgs = self.run_engine(txns, "2026-12-02T09:00")
        self.assertEqual(len(msgs), 1)
        self.assertIn("connected", msgs[0])
        self.state.save(date(2026, 12, 2))
        # the 80% level was already passed before start: no alert for it later
        self.assertEqual(self.run_engine(txns, "2026-12-02T11:00"), [])

    def test_budget_threshold_fires_once(self):
        txns = [tx("2026-12-01", -100, "COLES"), tx("2026-12-02", -45, "ALDI STORES")]
        msgs = self.run_engine(txns, "2026-12-02T10:00")
        self.assertTrue(any("Groceries: $145 of $175" in m for m in msgs), msgs)
        self.assertEqual([m for m in self.run_engine(txns, "2026-12-02T12:00") if "Groceries" in m], [])
        txns.append(tx("2026-12-03", -40, "WOOLWORTHS"))
        msgs = self.run_engine(txns, "2026-12-03T12:00")
        self.assertTrue(any("over budget" in m for m in msgs), msgs)

    def test_new_week_resets(self):
        txns = [tx("2026-11-30", -180, "COLES")]
        self.run_engine(txns, "2026-11-30T20:00")
        msgs = self.run_engine(txns + [tx("2026-12-07", -150, "COLES")], "2026-12-07T20:00")
        self.assertTrue(any("Groceries: $150 of $175" in m for m in msgs), msgs)

    def test_grocery_trip_nudge(self):
        # two taps at the same shop on the same day are one trip
        txns = [tx("2026-11-30", -20, "COLES"), tx("2026-12-01", -15, "ALDI STORES"), tx("2026-12-01", -3, "ALDI STORES")]
        self.assertFalse(any("trip number" in m for m in self.run_engine(txns, "2026-12-01T20:00")))
        txns.append(tx("2026-12-02", -12, "LOCAL SPICE MART"))
        msgs = self.run_engine(txns, "2026-12-02T20:00")
        self.assertTrue(any("trip number 3" in m for m in msgs), msgs)
        txns.append(tx("2026-12-03", -9, "COLES"))
        self.assertFalse(any("trip number" in m for m in self.run_engine(txns, "2026-12-03T20:00")))
        txns.append(tx("2026-12-04", -9, "WOOLWORTHS"))
        self.assertTrue(any("trip number 5" in m for m in self.run_engine(txns, "2026-12-04T20:00")))

    def test_large_purchase_and_card_watch(self):
        txns = [
            tx("2026-12-02", -210, "JB HI FI SYDNEY"),
            tx("2026-12-02", -30, "COLES 1234", account="card"),
            tx("2026-12-02", -2427, "Transfer to other Bank NetBank 1"),
        ]
        msgs = "\n".join(self.run_engine(txns, "2026-12-02T20:00"))
        self.assertIn("Big purchase: $210", msgs)
        self.assertIn("went on the credit card", msgs)
        self.assertNotIn("2,427", msgs)

    def test_bnpl_only_after_close_date(self):
        msgs = "\n".join(self.run_engine([tx("2026-12-05", -42.25, "Afterpay afterpay.com")], "2026-12-05T20:00"))
        self.assertNotIn("meant to be closed", msgs)
        msgs = "\n".join(self.run_engine([tx("2027-01-05", -42.25, "Afterpay afterpay.com")], "2027-01-05T20:00"))
        self.assertIn("meant to be closed", msgs)

    def test_trip_spending_kept_out_of_weekly(self):
        txns = [tx("2027-02-11", -160, "COLES QUEENSTOWN"), tx("2027-02-11", -2900, "CAFE QUEENSTOWN")]
        msgs = "\n".join(self.run_engine(txns, "2027-02-11T20:00"))
        self.assertNotIn("Groceries: $160", msgs)  # no weekly grocery alert for trip spending
        self.assertIn("NZ trip: $3,060 spent of $3,500", msgs)

    def test_weekly_summary_sunday_evening(self):
        txns = [tx("2026-12-01", -60, "COLES"), tx("2026-12-02", 1000, "Transfer from xx2222", account="saver")]
        self.assertFalse(any("Weekly money check" in m for m in self.run_engine(txns, "2026-12-06T12:00")))
        msgs = self.run_engine(txns, "2026-12-06T19:30")
        summary = next(m for m in msgs if "Weekly money check" in m)
        self.assertIn("Saved this month: $1,000 of $4,000", summary)
        self.assertFalse(any("Weekly money check" in m for m in self.run_engine(txns, "2026-12-06T21:30")))

    def test_reminder(self):
        msgs = self.run_engine([], "2026-12-10T09:00")
        self.assertIn("⏰ Reminder: Pay Zip", msgs)
        self.assertNotIn("⏰ Reminder: Pay Zip", self.run_engine([], "2026-12-10T11:00"))

    def test_savings_check(self):
        msgs = self.run_engine([tx("2026-12-05", 1500, "Transfer from xx2222", account="saver")], "2026-12-28T10:00")
        self.assertTrue(any("Move $2,500 to savings" in m for m in msgs), msgs)

    def test_state_has_no_amounts(self):
        st = State(Path(tempfile.mkdtemp()) / "s.json")
        st.data["initialized"] = True
        txns = self.cat.apply([tx("2026-12-02", -210.55, "JB HI FI SYDNEY")])
        Engine(self.cfg, st, at("2026-12-02T20:00")).run(txns)
        st.save(date(2026, 12, 2))
        raw = st.path.read_text()
        self.assertNotIn("210", raw)
        self.assertNotIn("JB", raw)


class SavingsTests(Base):
    def test_one_off_lump_sum_not_counted(self):
        txns = [tx("2026-12-03", 15000, "Transfer from xx3333", account="saver"), tx("2026-12-04", 900, "Transfer from xx2222", account="saver")]
        self.cat.apply(txns)
        self.assertEqual(Engine(self.cfg, self.state, at("2026-12-05T10:00")).savings_this_month(txns), 900)


if __name__ == "__main__":
    unittest.main()
