"""Weekly CSV upload: account detection, the transaction store, the Telegram upload flow,
the Sunday reminder and the import-csv command. No network: Telegram and Firestore are fakes."""

import io
import json
import os
import tempfile
import tomllib
import unittest
import urllib.error
from contextlib import redirect_stdout
from datetime import date, datetime
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

from spendwatch import bot
from spendwatch import config as config_mod
from spendwatch import service
from spendwatch.engine import Engine
from spendwatch.notify import Telegram
from spendwatch.sources import csvfiles
from spendwatch.sources.store import FirestoreStore, LocalStore, load
from spendwatch.state import State

TZ = ZoneInfo("Australia/Sydney")

CFG = """
[general]
source = "upload"

[accounts.joint_everyday]
label = "Joint everyday"
match = "1111"
aliases = ["joint", "commbank"]

[accounts.nab_grocery]
label = "NAB joint (groceries)"
match = "412345678"
aliases = ["NAB", "grocery"]

[accounts.credit_card]
label = "Credit card"
kind = "credit_card"
aliases = ["card", "credit card"]

[accounts.saver]
kind = "savings"

[budgets.groceries]
period = "week"
limit = 175

[ai]
enabled = false
"""

# CommBank NetBank: no header, oldest row first, running balance in the 4th column
CBA_WEEK = (
    '02/12/2026,"-50.00","COLES 1234 SYDNEY","+1384.00"\n'
    '07/12/2026,"-75.00","WOOLWORTHS 1234 SYDNEY","+1309.00"\n'
    '08/12/2026,"-75.00","COLES 1234 SYDNEY","+1234.00"\n'
)
# The next week's export overlaps by two rows
CBA_NEXT = (
    '07/12/2026,"-75.00","WOOLWORTHS 1234 SYDNEY","+1309.00"\n'
    '08/12/2026,"-75.00","COLES 1234 SYDNEY","+1234.00"\n'
    '10/12/2026,"-20.00","KMART 1234 SYDNEY","+1214.00"\n'
)
# NAB: header with the account number, newest row first
NAB_HEAD = "Date,Amount,Account Number,,Transaction Type,Transaction Details,Balance,Category,Merchant Name,Processed On\n"
NAB = NAB_HEAD + (
    "08 Dec 26,-30.00,41-234-5678,,EFTPOS DEBIT,ALDI STORES,470.00,Groceries,ALDI,\n"
    "08 Dec 26,-10.00,41-234-5678,,EFTPOS DEBIT,COLES,500.00,Groceries,Coles,\n"
    "01 Dec 26,200.00,41-234-5678,,TRANSFER CREDIT,J CITIZEN grocery,510.00,Transfers in,,\n"
)
# Credit card export: balance column empty
CARD = '05/12/2026,-12.50,"Uber *Eats Sydney",\n06/12/2026,-40.00,"Kmart Sydney",\n'


def cfg(text=CFG):
    return config_mod.parse(tomllib.loads(text))


class FakeSnap:
    def __init__(self, data):
        self.exists, self._data = data is not None, data

    def to_dict(self):
        return json.loads(json.dumps(self._data)) if self._data is not None else None


class FakeDoc:
    def __init__(self, coll, doc_id):
        self.coll, self.id = coll, doc_id

    def get(self):
        return FakeSnap(self.coll.get(self.id))

    def set(self, data):
        self.coll[self.id] = json.loads(json.dumps(data))  # Firestore stores plain values


class FakeCollection:
    def __init__(self, docs):
        self.docs = docs

    def document(self, doc_id):
        return FakeDoc(self.docs, doc_id)


class FakeFirestore:
    """Just the calls the store and FirestoreState use: collection(name).document(id).get()/set()."""

    def __init__(self):
        self.data: dict[str, dict] = {}

    def collection(self, name):
        return FakeCollection(self.data.setdefault(name, {}))

    def documents(self) -> int:
        return sum(len(docs) for docs in self.data.values())


class FakeTelegram:
    def __init__(self, files=None, allowed=("-100",)):
        self.files, self._allowed, self.sent = files or {}, set(allowed), []

    def allowed(self, chat_id, user_id=None):
        return str(chat_id) in self._allowed

    def download(self, file_id):
        if file_id not in self.files:
            raise RuntimeError("Telegram file download failed (HTTPError)")
        return self.files[file_id]

    def send_to(self, chat_id, text):
        self.sent.append((chat_id, text))

    def send(self, text):
        self.sent.append(("all", text))


def doc_update(file_name="CSVData.csv", caption=None, chat_id=-100, file_id="f1", size=300):
    msg = {"chat": {"id": chat_id, "type": "group"}, "from": {"id": 5},
           "document": {"file_id": file_id, "file_name": file_name, "file_size": size}}
    if caption is not None:
        msg["caption"] = caption
    return {"update_id": 7, "message": msg}


class DetectionTests(unittest.TestCase):
    def setUp(self):
        self.cfg = cfg()

    def detect(self, caption="", name="CSVData.csv", text=CBA_WEEK, stored=None):
        return bot.detect_account(self.cfg, caption, name, text, csvfiles.read_text(text, "?"), stored)

    def test_caption_by_alias_or_key_any_case(self):
        self.assertEqual(self.detect("Joint"), "joint_everyday")
        self.assertEqual(self.detect("this week's CARD"), "credit_card")
        self.assertEqual(self.detect("credit card"), "credit_card")
        self.assertEqual(self.detect("nab"), "nab_grocery")
        self.assertEqual(self.detect("saver"), "saver")  # the account key always works

    def test_whole_words_only(self):
        self.assertIsNone(bot.match_account(self.cfg, "jointly"))
        self.assertIsNone(bot.match_account(self.cfg, "cardigan"))

    def test_file_name(self):
        self.assertEqual(self.detect(name="cba_credit_card.csv"), "credit_card")
        self.assertEqual(self.detect(name="Joint-Dec.CSV"), "joint_everyday")

    def test_caption_beats_file_name(self):
        self.assertEqual(self.detect("card", name="joint.csv"), "credit_card")

    def test_nab_header_account_number_beats_file_name(self):
        # "joint" in the file name would point at the CommBank account; the number in the file wins
        self.assertEqual(self.detect(name="nab_joint.csv", text=NAB), "nab_grocery")

    def test_nab_header_without_number_uses_the_nab_account(self):
        text = NAB.replace("41-234-5678", "")
        self.assertEqual(self.detect(text=text), "nab_grocery")

    def test_history_match(self):
        st = LocalStore(None)
        st.add("joint_everyday", csvfiles.read_text(CBA_WEEK, "joint_everyday"), date(2026, 12, 8))
        self.assertEqual(self.detect(text=CBA_NEXT, stored=st.transactions), "joint_everyday")

    def test_unknown(self):
        self.assertIsNone(self.detect())
        self.assertIsNone(self.detect(stored=LocalStore(None).transactions))
        self.assertIn('"joint", "NAB" or "card"', bot.unknown_account_reply(self.cfg))

    def test_tie_is_unknown(self):
        c = cfg(CFG.replace('aliases = ["NAB", "grocery"]', 'aliases = ["NAB", "commbank"]'))
        self.assertIsNone(bot.match_account(c, "commbank"))
        self.assertEqual(bot.match_account(c, "commbank joint"), "joint_everyday")

    def test_resolve_account_for_command_line(self):
        self.assertEqual(bot.resolve_account(self.cfg, "joint"), "joint_everyday")
        self.assertEqual(bot.resolve_account(self.cfg, "nab_grocery"), "nab_grocery")
        self.assertIsNone(bot.resolve_account(self.cfg, "amex"))


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.cfg = cfg()

    def check_dedup(self, st):
        a = st.add("joint_everyday", csvfiles.read_text(CBA_WEEK, "joint_everyday"), date(2026, 12, 8))
        self.assertEqual((len(a.new), a.rows), (3, 3))
        b = st.add("joint_everyday", csvfiles.read_text(CBA_NEXT, "joint_everyday"), date(2026, 12, 13))
        self.assertEqual((len(b.new), b.rows), (1, 3))
        self.assertEqual(b.new[0].description, "KMART 1234 SYDNEY")
        c = st.add("joint_everyday", csvfiles.read_text(CBA_NEXT, "joint_everyday"), date(2026, 12, 13))
        self.assertEqual(len(c.new), 0)
        txns, balances = load(self.cfg, date(2026, 11, 1), st, today=date(2026, 12, 13))
        self.assertEqual(len(txns), 4)
        self.assertEqual(balances, {"joint_everyday": 1214.0})
        self.assertEqual(st.uploads(), {"joint_everyday": date(2026, 12, 13)})

    def test_dedup_local(self):
        self.check_dedup(LocalStore(None))

    def test_dedup_firestore_layout(self):
        db = FakeFirestore()
        self.check_dedup(FirestoreStore(db))
        months = db.data["spendwatch_txns"]
        self.assertEqual(set(months), {"joint_everyday_2026-12"})
        doc = months["joint_everyday_2026-12"]
        self.assertIsInstance(doc["json"], str)
        self.assertEqual(len(json.loads(doc["json"])), 4)
        self.assertEqual(db.data["spendwatch"]["balances"]["joint_everyday"],
                         {"balance": 1214.0, "date": "2026-12-10", "uploaded": "2026-12-13"})

    def test_one_document_per_month(self):
        db = FakeFirestore()
        text = '28/11/2026,-5.00,"A",100.00\n03/12/2026,-5.00,"B",95.00\n'
        FirestoreStore(db).add("joint_everyday", csvfiles.read_text(text, "joint_everyday"), date(2026, 12, 8))
        self.assertEqual(set(db.data["spendwatch_txns"]), {"joint_everyday_2026-11", "joint_everyday_2026-12"})

    def test_local_file_round_trip(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "txns.json"
            LocalStore(path).add("nab_grocery", csvfiles.read_text(NAB, "nab_grocery"), date(2026, 12, 8))
            again = LocalStore(path)
            self.assertEqual(again.balances(), {"nab_grocery": 470.0})
            self.assertEqual(len(again.transactions("nab_grocery", date(2026, 12, 1), date(2026, 12, 31))), 3)

    def test_balance_from_latest_row(self):
        # oldest first (CommBank): the last row
        self.assertEqual(csvfiles.latest_balance(csvfiles.read_text(CBA_WEEK, "j")), (1234.0, date(2026, 12, 8)))
        # newest first (NAB): the first row, even though two rows share the latest date
        self.assertEqual(csvfiles.latest_balance(csvfiles.read_text(NAB, "n")), (470.0, date(2026, 12, 8)))
        # no balance column
        self.assertIsNone(csvfiles.latest_balance(csvfiles.read_text(CARD, "c")))

    def test_older_export_keeps_newer_balance(self):
        st = LocalStore(None)
        st.add("joint_everyday", csvfiles.read_text(CBA_NEXT, "joint_everyday"), date(2026, 12, 13))
        st.add("joint_everyday", csvfiles.read_text(CBA_WEEK, "joint_everyday"), date(2026, 12, 14))
        self.assertEqual(st.balances(), {"joint_everyday": 1214.0})
        self.assertEqual(st.uploads(), {"joint_everyday": date(2026, 12, 14)})

    def test_card_upload_has_no_balance(self):
        st = LocalStore(None)
        r = st.add("credit_card", csvfiles.read_text(CARD, "credit_card"), date(2026, 12, 8))
        self.assertIsNone(r.balance)
        self.assertEqual(st.balances(), {})
        self.assertIn("credit_card", st.uploads())


class UploadFlowTests(unittest.TestCase):
    def setUp(self):
        self.cfg = cfg()
        self.now = datetime(2026, 12, 8, 9, 0, tzinfo=TZ)  # a Tuesday
        self.no_gold = mock.patch("spendwatch.prices.gold_aud_per_gram", return_value=None)
        self.no_gold.start()
        self.db = FakeFirestore()
        self.store = FirestoreStore(self.db)
        self.state = State(None)
        self.state.data["initialized"] = True

    def tearDown(self):
        self.no_gold.stop()

    def send(self, update, files):
        tg = FakeTelegram(files)
        with redirect_stdout(io.StringIO()) as out:
            done = service.answer_update(update, self.cfg, tg, self.now, state=self.state, store=self.store)
        return done, tg, out.getvalue()

    def test_upload_reply_then_alerts(self):
        done, tg, log = self.send(doc_update(caption="joint"), {"f1": CBA_WEEK.encode()})
        self.assertTrue(done)
        chat, reply = tg.sent[0]
        self.assertEqual(chat, -100)
        self.assertEqual(
            reply,
            "✅ Joint everyday: 3 new transactions (2–8 Dec), balance $1,234.\n• Groceries: $25 left this week",
        )
        # then the normal checks ran once: groceries passed 80% of the weekly budget
        alerts = [t for c, t in tg.sent[1:] if c == "all"]
        self.assertTrue(any("Groceries: $150 of $175 this week (86%)" in a for a in alerts), alerts)
        self.assertTrue(self.state.sent("budget:groceries:W2026-12-07:0.8"))
        # the stored data is in Firestore and the log has counts only
        self.assertIn("joint_everyday_2026-12", self.db.data["spendwatch_txns"])
        self.assertEqual(log.strip(), "spendwatch: csv upload, 3 rows, 3 new")
        self.assertNotIn("1234", log)

    def test_same_file_again(self):
        self.send(doc_update(caption="joint"), {"f1": CBA_WEEK.encode()})
        _, tg, _ = self.send(doc_update(caption="joint"), {"f1": CBA_WEEK.encode()})
        self.assertTrue(tg.sent[0][1].startswith(
            "✅ Joint everyday: no new transactions (all 3 were already saved), balance $1,234."))

    def test_nab_recognised_by_header_and_bom(self):
        _, tg, _ = self.send(doc_update(file_name="TransactionHistory.csv"), {"f1": b"\xef\xbb\xbf" + NAB.encode()})
        self.assertTrue(tg.sent[0][1].startswith("✅ NAB joint (groceries): 3 new transactions (1–8 Dec), balance $470."))

    def test_unknown_account_asks_for_caption(self):
        done, tg, _ = self.send(doc_update(), {"f1": CBA_WEEK.encode()})
        self.assertTrue(done)
        self.assertEqual(len(tg.sent), 1)
        self.assertIn("Send it again with a caption such as", tg.sent[0][1])
        self.assertEqual(self.db.data.get("spendwatch_txns", {}), {})

    def test_strangers_cannot_upload(self):
        done, tg, _ = self.send(doc_update(caption="joint", chat_id=-999), {"f1": CBA_WEEK.encode()})
        self.assertFalse(done)
        self.assertEqual(tg.sent, [])
        self.assertEqual(self.db.documents(), 0)

    def test_non_csv_documents_are_ignored(self):
        done, tg, _ = self.send(doc_update(file_name="statement.pdf", caption="joint"), {"f1": b"%PDF"})
        self.assertFalse(done)
        self.assertEqual(tg.sent, [])

    def test_unreadable_file(self):
        _, tg, _ = self.send(doc_update(caption="joint"), {"f1": b"hello,world\nnot,a,statement\n"})
        self.assertIn("couldn't read any transactions", tg.sent[0][1])

    def test_download_failure(self):
        _, tg, _ = self.send(doc_update(caption="joint", file_id="missing"), {})
        self.assertIn("couldn't download", tg.sent[0][1])

    def test_uploads_off_when_source_is_basiq(self):
        self.cfg = cfg(CFG.replace('source = "upload"', 'source = "basiq"'))
        _, tg, _ = self.send(doc_update(caption="joint"), {"f1": CBA_WEEK.encode()})
        self.assertIn("switched off", tg.sent[0][1])
        self.assertEqual(self.db.documents(), 0)

    def test_commands_read_the_store(self):
        self.send(doc_update(caption="joint"), {"f1": CBA_WEEK.encode()})
        tg = FakeTelegram()
        update = {"update_id": 8, "message": {"text": "/budget", "chat": {"id": -100, "type": "group"}, "from": {"id": 5}}}
        service.answer_update(update, self.cfg, tg, self.now, state=self.state, store=self.store)
        self.assertIn("Groceries: $25 left this week", tg.sent[0][1])

    def test_scheduled_check_reads_the_store(self):
        self.store.add("joint_everyday", csvfiles.read_text(CBA_WEEK, "joint_everyday"), self.now.date())
        tg = FakeTelegram()
        checked, sent = service.run_checks(self.cfg, self.state, self.now, tg, store=self.store)
        self.assertEqual(checked, 3)
        self.assertEqual(sent, 1)  # the 80% groceries alert


class TelegramDownloadTests(unittest.TestCase):
    def test_file_url_and_token_never_in_errors(self):
        tg = Telegram(token="123:SECRET", chat_ids="-100")
        with mock.patch.object(tg, "_post", return_value={"result": {"file_path": "documents/file_1.csv"}}), \
                mock.patch("urllib.request.urlopen",
                           side_effect=urllib.error.URLError("https://api.telegram.org/file/bot123:SECRET/x")):
            with self.assertRaises(RuntimeError) as e:
                tg.download("abc")
        self.assertNotIn("SECRET", str(e.exception))
        self.assertNotIn("api.telegram.org", str(e.exception))

    def test_download_uses_file_path(self):
        tg = Telegram(token="123:SECRET", chat_ids="-100")
        seen = {}

        class Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake_open(url, timeout=0):
            seen["url"] = url
            return Resp(b"data")

        with mock.patch.object(tg, "_post", return_value={"result": {"file_path": "documents/file_1.csv"}}), \
                mock.patch("urllib.request.urlopen", side_effect=fake_open):
            self.assertEqual(tg.download("abc"), b"data")
        self.assertEqual(seen["url"], "https://api.telegram.org/file/bot123:SECRET/documents/file_1.csv")


class ReminderTests(unittest.TestCase):
    def setUp(self):
        self.cfg = cfg()
        self.state = State(None)
        self.state.data["initialized"] = True

    def run_at(self, when, uploads):
        return [m for m in Engine(self.cfg, self.state, when, uploads=uploads).run([], {}) if m.startswith("📥")]

    def test_fires_once_on_sunday_afternoon(self):
        uploads = {"joint_everyday": date(2026, 12, 6)}  # last Sunday: a week ago
        sat = datetime(2026, 12, 12, 16, 0, tzinfo=TZ)
        sun_morning = datetime(2026, 12, 13, 14, 0, tzinfo=TZ)
        sun = datetime(2026, 12, 13, 15, 17, tzinfo=TZ)
        self.assertEqual(self.run_at(sat, uploads), [])
        self.assertEqual(self.run_at(sun_morning, uploads), [])
        self.assertEqual(self.run_at(sun, uploads), ["📥 Time for this week's statements: joint, NAB, card."])
        self.assertEqual(self.run_at(sun.replace(hour=18), uploads), [])  # only once
        # and again the next Sunday
        self.assertEqual(len(self.run_at(datetime(2026, 12, 20, 15, 17, tzinfo=TZ), uploads)), 1)

    def test_only_accounts_not_uploaded_this_week(self):
        uploads = {"joint_everyday": date(2026, 12, 10), "nab_grocery": date(2026, 12, 7)}
        msgs = self.run_at(datetime(2026, 12, 13, 15, 17, tzinfo=TZ), uploads)
        self.assertEqual(msgs, ["📥 Time for this week's statements: card."])  # saver has no aliases

    def test_quiet_when_all_uploaded(self):
        uploads = {k: date(2026, 12, 12) for k in ("joint_everyday", "nab_grocery", "credit_card")}
        self.assertEqual(self.run_at(datetime(2026, 12, 13, 15, 17, tzinfo=TZ), uploads), [])
        self.assertFalse(any(k.startswith("upload:") for k in self.state.data["sent"]))

    def test_not_for_open_banking(self):
        self.cfg = cfg(CFG.replace('source = "upload"', 'source = "basiq"'))
        self.assertEqual(self.run_at(datetime(2026, 12, 13, 15, 17, tzinfo=TZ), {}), [])


class ConfigAndCliTests(unittest.TestCase):
    def test_source_and_aliases(self):
        c = cfg()
        self.assertEqual(c.source, "upload")
        self.assertEqual(c.account("joint_everyday").aliases, ["joint", "commbank"])
        self.assertEqual(c.account("saver").aliases, [])
        self.assertEqual(config_mod.parse({}).source, "basiq")
        with self.assertRaises(ValueError):
            config_mod.parse({"general": {"source": "email"}})

    def test_example_config_parses(self):
        c = config_mod.load(Path(__file__).resolve().parent.parent / "config.example.toml")
        self.assertEqual(c.source, "upload")
        self.assertTrue(all(a.aliases for a in c.accounts if a.kind != "savings"))

    def test_import_csv(self):
        from spendwatch.__main__ import main

        with tempfile.TemporaryDirectory() as d:
            cfg_path, store_path = Path(d) / "config.toml", Path(d) / "txns.json"
            cfg_path.write_text(CFG, encoding="utf-8")
            joint, nab = Path(d) / "CSVData.csv", Path(d) / "export.csv"
            joint.write_text(CBA_WEEK, encoding="utf-8")
            nab.write_text(NAB, encoding="utf-8")
            base = ["--config", str(cfg_path), "import-csv", "--store", str(store_path)]
            with redirect_stdout(io.StringIO()) as out:
                self.assertEqual(main(base + [str(joint), "--account", "joint"]), 0)
                self.assertEqual(main(base + [str(joint), "--account", "joint"]), 0)
                self.assertEqual(main(base + [str(nab)]), 0)  # recognised from the NAB header
                self.assertEqual(main(base + [str(joint), "--account", "amex"]), 1)
            lines = out.getvalue().splitlines()
            self.assertTrue(lines[0].startswith("joint_everyday: 3 new transaction(s) (2026-12-02 to 2026-12-08), 0 already stored"))
            self.assertTrue(lines[1].startswith("joint_everyday: 0 new transaction(s), 3 already stored"))
            self.assertTrue(lines[2].startswith("nab_grocery: 3 new"))
            self.assertIn("Unknown account 'amex'", lines[3])
            self.assertNotIn("1234", out.getvalue().replace(str(store_path), ""))  # counts, not amounts
            st = LocalStore(store_path)
            self.assertEqual(st.balances(), {"joint_everyday": 1234.0, "nab_grocery": 470.0})


if __name__ == "__main__":
    unittest.main()
