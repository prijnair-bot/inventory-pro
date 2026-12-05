"""Transactions from CSV exports sent to the bot (``[general] source = "upload"``).

Two back ends with the same interface:

- ``FirestoreStore`` (Firebase): collection ``spendwatch_txns`` holds one document per
  account per month, id ``<account>_<YYYY-MM>``, with that month's transactions as a JSON
  string. The document ``spendwatch/balances`` holds, per account, the latest balance,
  the date it applies to, and the date of the last upload.
- ``LocalStore``: the same data in one JSON file (default ``.state/txns.json``, git-ignored),
  for the command line and tests.

``load(cfg, since)`` returns ``(transactions, balances)``, the same shape as
``basiq.fetch()``, so the rest of SpendWatch doesn't care where the data came from.
"""

from __future__ import annotations

import json
import os
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from ..config import Config
from ..models import Transaction
from . import csvfiles

TXN_COLLECTION = "spendwatch_txns"
DEFAULT_PATH = ".state/txns.json"
_FIELDS = ("id", "amount", "description", "account", "merchant", "hint")


def to_dict(t: Transaction) -> dict:
    d = {k: getattr(t, k) for k in _FIELDS}
    d["date"] = t.date.isoformat()
    return d


def from_dict(d: dict) -> Transaction:
    return Transaction(
        id=d["id"],
        date=date.fromisoformat(d["date"]),
        amount=float(d["amount"]),
        description=d.get("description", ""),
        account=d["account"],
        merchant=d.get("merchant", ""),
        hint=d.get("hint", ""),
    )


def month_key(d: date) -> str:
    return f"{d:%Y-%m}"


def months_between(start: date, end: date) -> list[str]:
    out, y, m = [], start.year, start.month
    while (y, m) <= (end.year, end.month):
        out.append(f"{y:04d}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


@dataclass
class AddResult:
    account: str
    new: list[Transaction]  # transactions not stored before
    rows: int  # transactions in the file
    balance: float | None  # latest known balance for the account after this upload
    balance_date: date | None

    @property
    def first(self) -> date | None:
        return min((t.date for t in self.new), default=None)

    @property
    def last(self) -> date | None:
        return max((t.date for t in self.new), default=None)


class Store:
    """Shared logic; back ends implement the four storage methods."""

    # -- storage (back end) ----------------------------------------------
    def get_month(self, account: str, month: str) -> list[dict]:
        raise NotImplementedError

    def put_month(self, account: str, month: str, rows: list[dict]) -> None:
        raise NotImplementedError

    def get_meta(self) -> dict:
        raise NotImplementedError

    def put_meta(self, meta: dict) -> None:
        raise NotImplementedError

    # -- operations ------------------------------------------------------
    def add(self, account: str, txns: list[Transaction], today: date) -> AddResult:
        """Store one export for one account. Transactions already stored (same id) are
        skipped, so overlapping exports are fine. Records the upload date, and the balance
        from the export's latest row if it is newer than the one held."""
        by_month: dict[str, list[Transaction]] = defaultdict(list)
        for t in txns:
            by_month[month_key(t.date)].append(t)
        new: list[Transaction] = []
        for month, items in sorted(by_month.items()):
            rows = self.get_month(account, month)
            have = {r["id"] for r in rows}
            fresh = []
            for t in items:
                if t.id not in have:
                    have.add(t.id)
                    fresh.append(t)
            if fresh:
                rows += [to_dict(t) for t in fresh]
                rows.sort(key=lambda r: (r["date"], r["id"]))
                self.put_month(account, month, rows)
                new += fresh

        meta = self.get_meta()
        info = dict(meta.get(account) or {})
        info["uploaded"] = today.isoformat()
        latest = csvfiles.latest_balance(txns)
        if latest:
            bal, on = latest
            if not info.get("date") or on.isoformat() >= info["date"]:
                info["balance"], info["date"] = round(bal, 2), on.isoformat()
        meta[account] = info
        self.put_meta(meta)
        on = info.get("date")
        return AddResult(account, new, len(txns), info.get("balance"), date.fromisoformat(on) if on else None)

    def transactions(self, account: str, start: date, end: date) -> list[Transaction]:
        out = []
        for m in months_between(start, end):
            out += [from_dict(r) for r in self.get_month(account, m)]
        return [t for t in out if start <= t.date <= end]

    def balances(self) -> dict[str, float]:
        return {
            k: float(v["balance"])
            for k, v in self.get_meta().items()
            if isinstance(v, dict) and v.get("balance") is not None
        }

    def uploads(self) -> dict[str, date]:
        """Date of the last upload per account."""
        return {
            k: date.fromisoformat(v["uploaded"])
            for k, v in self.get_meta().items()
            if isinstance(v, dict) and v.get("uploaded")
        }


class LocalStore(Store):
    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else None
        self.data: dict = {"months": {}, "balances": {}}
        if self.path and self.path.exists():
            self.data.update(json.loads(self.path.read_text(encoding="utf-8")))

    def _save(self) -> None:
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.data, indent=1, sort_keys=True), encoding="utf-8")

    def get_month(self, account, month):
        return [dict(r) for r in self.data["months"].get(f"{account}_{month}", [])]

    def put_month(self, account, month, rows):
        self.data["months"][f"{account}_{month}"] = rows
        self._save()

    def get_meta(self):
        return json.loads(json.dumps(self.data["balances"]))

    def put_meta(self, meta):
        self.data["balances"] = meta
        self._save()


class FirestoreStore(Store):
    """``client`` is a ``firestore.client()`` (or a fake with the same calls in tests)."""

    def __init__(self, client):
        self.txns = client.collection(TXN_COLLECTION)
        self.meta_ref = client.collection("spendwatch").document("balances")

    def get_month(self, account, month):
        snap = self.txns.document(f"{account}_{month}").get()
        raw = (snap.to_dict() or {}).get("json") if snap.exists else None
        return json.loads(raw) if raw else []

    def put_month(self, account, month, rows):
        self.txns.document(f"{account}_{month}").set(
            {"account": account, "month": month, "count": len(rows), "json": json.dumps(rows)}
        )

    def get_meta(self):
        snap = self.meta_ref.get()
        return dict(snap.to_dict() or {}) if snap.exists else {}

    def put_meta(self, meta):
        self.meta_ref.set(meta)


def default_store() -> Store:
    return LocalStore(os.environ.get("SPENDWATCH_STORE", DEFAULT_PATH))


def load(cfg: Config, since: date, store: Store | None = None, today: date | None = None
         ) -> tuple[list[Transaction], dict[str, float]]:
    store = store or default_store()
    today = today or datetime.now(ZoneInfo(cfg.timezone)).date()
    txns: list[Transaction] = []
    for acc in cfg.accounts:
        txns += store.transactions(acc.key, since, today)
    return txns, store.balances()
