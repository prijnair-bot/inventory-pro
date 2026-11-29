"""Small JSON state so each alert is sent once.

It stores opaque keys (period ids, hashed transaction fingerprints) with the
date they were recorded, the Telegram message position, and the public gold
price per month: no balances, purchases or merchant names.
"""

from __future__ import annotations

import hashlib
import json
from datetime import date, timedelta
from pathlib import Path

KEEP_DAYS = 120


class State:
    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else None
        self.data: dict = {"initialized": False, "seen": {}, "sent": {}}
        if self.path and self.path.exists():
            try:
                self.data.update(json.loads(self.path.read_text()))
            except (OSError, ValueError):
                pass

    @property
    def initialized(self) -> bool:
        return bool(self.data.get("initialized"))

    @staticmethod
    def fingerprint(*parts) -> str:
        return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()[:20]

    def seen(self, key: str) -> bool:
        return key in self.data["seen"]

    def mark_seen(self, key: str, today: date) -> None:
        self.data["seen"].setdefault(key, today.isoformat())

    def sent(self, key: str) -> bool:
        return key in self.data["sent"]

    def mark_sent(self, key: str, today: date) -> None:
        self.data["sent"].setdefault(key, today.isoformat())

    def save(self, today: date) -> None:
        cutoff = (today - timedelta(days=KEEP_DAYS)).isoformat()
        for k in ("seen", "sent"):
            self.data[k] = {key: d for key, d in self.data[k].items() if d >= cutoff}
        self.data["initialized"] = True
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.data, indent=1, sort_keys=True))
