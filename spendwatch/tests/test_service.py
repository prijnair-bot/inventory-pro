import json
import os
import tomllib
import unittest
from datetime import date, datetime
from unittest import mock
from zoneinfo import ZoneInfo

from spendwatch import config as config_mod
from spendwatch import service
from spendwatch.models import Transaction
from spendwatch.notify import Telegram
from spendwatch.state import State

TZ = ZoneInfo("Australia/Sydney")
CFG = tomllib.loads("""
[accounts.joint]
kind = "everyday"
[budgets.groceries]
period = "week"
limit = 175
[ai]
enabled = false
""")


def tx(d, amount, desc):
    return Transaction(id=d + desc, date=date.fromisoformat(d), amount=amount, description=desc, account="joint")


class FakeTelegram:
    def __init__(self, allowed=("-100",)):
        self.sent, self._allowed = [], set(allowed)

    def allowed(self, chat_id, user_id=None):
        return str(chat_id) in self._allowed

    def send_to(self, chat_id, text):
        self.sent.append((chat_id, text))

    def send(self, text):
        self.sent.append(("all", text))


def update(text, chat_id=-100, chat_type="group"):
    return {"update_id": 1, "message": {"text": text, "chat": {"id": chat_id, "type": chat_type}, "from": {"id": 5}}}


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.cfg = config_mod.parse(CFG)
        self.now = datetime(2026, 12, 8, 9, 0, tzinfo=TZ)
        self.data = ([tx("2026-12-07", -100, "COLES 1234")], {"joint": 1500})
        self.no_gold = mock.patch("spendwatch.prices.gold_aud_per_gram", return_value=None)
        self.no_gold.start()

    def tearDown(self):
        self.no_gold.stop()

    def test_answer_from_household_chat(self):
        tg = FakeTelegram()
        self.assertTrue(service.answer_update(update("/budget"), self.cfg, tg, self.now, load=lambda: self.data))
        self.assertEqual(tg.sent[0][0], -100)
        self.assertIn("Groceries: $75 left this week", tg.sent[0][1])

    def test_strangers_and_non_text_are_ignored(self):
        tg = FakeTelegram()
        self.assertFalse(service.answer_update(update("/budget", chat_id=-999), self.cfg, tg, self.now, load=lambda: self.data))
        self.assertFalse(service.answer_update({"update_id": 2, "message": {"chat": {"id": -100}}}, self.cfg, tg, self.now))
        self.assertFalse(service.answer_update(update("hello all"), self.cfg, tg, self.now, load=lambda: self.data))
        self.assertEqual(tg.sent, [])

    def test_run_checks_sends_and_saves(self):
        tg = FakeTelegram()
        st = State(None)
        checked, sent = service.run_checks(self.cfg, st, self.now, tg, load=lambda: self.data)
        self.assertEqual((checked, sent), (1, 1))
        self.assertIn("connected", tg.sent[0][1])
        self.assertTrue(st.initialized)

    def test_refresh_every_few_hours(self):
        st = State(None)
        self.assertTrue(service.should_refresh(st, self.now))
        st.data["basiq_refreshed"] = datetime(2026, 12, 8, 7, 30, tzinfo=TZ).isoformat()
        self.assertFalse(service.should_refresh(st, self.now))
        st.data["basiq_refreshed"] = datetime(2026, 12, 8, 5, 0, tzinfo=TZ).isoformat()
        self.assertTrue(service.should_refresh(st, self.now))

    def test_live_load_passes_refresh_flag(self):
        calls = []

        def fake_fetch(cfg, since, refresh=True):
            calls.append(refresh)
            return list(self.data[0]) + [tx("2026-12-09", -5, "FUTURE")], self.data[1]

        txns, bal = service.load_live(self.cfg, self.now, refresh=False, fetch=fake_fetch)
        self.assertEqual(calls, [False])
        self.assertEqual(len(txns), 1)  # nothing dated after today
        self.assertEqual(txns[0].category, "groceries")


try:
    import firebase_functions  # noqa: F401

    HAVE_FIREBASE = True
except ImportError:
    HAVE_FIREBASE = False


class FakeSnap:
    def __init__(self, data):
        self.exists, self._data = data is not None, data

    def to_dict(self):
        return self._data


class FakeRef:
    def __init__(self, store):
        self.store = store

    def get(self):
        return FakeSnap(self.store.get("doc"))

    def set(self, data):
        self.store["doc"] = data


class FakeDb:
    def __init__(self):
        self.store = {}

    def collection(self, name):
        return self

    def document(self, doc_id):
        return FakeRef(self.store)


@unittest.skipUnless(HAVE_FIREBASE, "firebase-functions not installed")
class FirebaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with mock.patch("firebase_admin.initialize_app"), mock.patch("firebase_admin.get_app", side_effect=ValueError):
            import main

        cls.main = main

    def test_firestore_state_round_trip(self):
        db = FakeDb()
        st = self.main.FirestoreState("alerts", client=db)
        self.assertFalse(st.initialized)
        st.mark_sent("budget:groceries:W2026-12-07:0.8", date(2026, 12, 8))
        st.save(date(2026, 12, 8))
        again = self.main.FirestoreState("alerts", client=db)
        self.assertTrue(again.initialized)
        self.assertTrue(again.sent("budget:groceries:W2026-12-07:0.8"))
        self.assertIsInstance(db.store["doc"]["json"], str)

    def test_webhook_rejects_wrong_secret(self):
        from flask import Flask

        app = Flask(__name__)
        with mock.patch.dict(os.environ, {"TELEGRAM_WEBHOOK_SECRET": "right"}):
            with app.test_request_context("/", method="POST", json=update("/help"),
                                          headers={"X-Telegram-Bot-Api-Secret-Token": "wrong"}):
                from flask import request

                resp = self.main.telegram.__wrapped__(request) if hasattr(self.main.telegram, "__wrapped__") else None
                if resp is None:
                    self.skipTest("cannot reach the undecorated function")
                self.assertEqual(resp.status_code, 403)


if __name__ == "__main__":
    unittest.main()
