"""Firebase Cloud Functions for SpendWatch (Python, 2nd gen, Sydney region).

check_spending  every hour from 6:17am to 10:17pm Sydney time: load transactions
                (Open Banking, or the CSV uploads in Firestore), send the alerts that are due.
telegram        HTTPS webhook: Telegram posts each message here and the bot replies
                straight away. CSV exports sent to the group are stored and checked.

Secrets (Cloud Secret Manager, set with `firebase functions:secrets:set`):
  SPENDWATCH_CONFIG, TELEGRAM_BOT_TOKEN, TELEGRAM_WEBHOOK_SECRET, BASIQ_API_KEY, ANTHROPIC_API_KEY
Plain settings (the git-ignored .env file next to this one, see .env.example):
  TELEGRAM_CHAT_ID, TELEGRAM_ALLOWED_USERS, BASIQ_USER_ID

Alert state (which alerts were already sent) lives in Firestore at spendwatch/alerts.
Uploaded transactions (source = "upload") live in spendwatch_txns/<account>_<YYYY-MM>,
the latest balances in spendwatch/balances.
"""

from __future__ import annotations

import json
import os
import sys
from datetime import date, datetime
from zoneinfo import ZoneInfo

import firebase_admin
from firebase_admin import firestore
from firebase_functions import https_fn, options, scheduler_fn

from spendwatch import config as config_mod
from spendwatch import service
from spendwatch.notify import Telegram
from spendwatch.sources.store import FirestoreStore
from spendwatch.state import State

try:
    firebase_admin.get_app()
except ValueError:  # not initialised yet (the module can be loaded more than once)
    firebase_admin.initialize_app()

options.set_global_options(
    region=options.SupportedRegion.AUSTRALIA_SOUTHEAST1,
    memory=options.MemoryOption.MB_512,
    max_instances=2,
)

SECRETS = [
    "SPENDWATCH_CONFIG",
    "TELEGRAM_BOT_TOKEN",
    "TELEGRAM_WEBHOOK_SECRET",
    "BASIQ_API_KEY",
    "ANTHROPIC_API_KEY",
]


class FirestoreState(State):
    """The same small state as the local JSON file, kept in one Firestore document."""

    def __init__(self, doc_id: str = "alerts", client=None):
        super().__init__(None)
        db = client or firestore.client()
        self.ref = db.collection("spendwatch").document(doc_id)
        snap = self.ref.get()
        if snap.exists:
            raw = (snap.to_dict() or {}).get("json")
            if raw:
                self.data.update(json.loads(raw))

    def save(self, today: date) -> None:
        super().save(today)  # prunes old keys
        self.ref.set({"json": json.dumps(self.data), "saved_on": today.isoformat()})


def _now(cfg) -> datetime:
    return datetime.now(ZoneInfo(cfg.timezone))


@scheduler_fn.on_schedule(
    schedule="17 6-22 * * *",
    timezone=scheduler_fn.Timezone("Australia/Sydney"),
    secrets=SECRETS,
    timeout_sec=300,
)
def check_spending(event: scheduler_fn.ScheduledEvent) -> None:
    cfg = config_mod.load()
    checked, sent = service.run_checks(cfg, FirestoreState("alerts"), _now(cfg), Telegram(),
                                       store=FirestoreStore(firestore.client()))
    # Counts only: never log amounts, merchants or balances.
    print(f"spendwatch: {checked} transactions checked, {sent} message(s) sent")


@https_fn.on_request(secrets=SECRETS, timeout_sec=120)
def telegram(req: https_fn.Request) -> https_fn.Response:
    expected = os.environ.get("TELEGRAM_WEBHOOK_SECRET", "")
    if not expected or req.headers.get("X-Telegram-Bot-Api-Secret-Token") != expected:
        return https_fn.Response("forbidden", status=403)
    update = req.get_json(silent=True) or {}
    try:
        cfg = config_mod.load()
        # The state is read for the gold price history; it is saved only after a CSV upload,
        # when the alert checks run once.
        service.answer_update(update, cfg, Telegram(), _now(cfg), state=FirestoreState("alerts"),
                              store=FirestoreStore(firestore.client()))
    except Exception as e:  # always answer 200, or Telegram keeps re-sending the message
        print(f"spendwatch: webhook error {type(e).__name__}", file=sys.stderr)
    return https_fn.Response("ok")
