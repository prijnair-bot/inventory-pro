"""Configuration loading.

The real config holds personal details (names, budgets, account ids), so it is
never committed. It is read from, in order:

1. the path given with ``--config``
2. the ``SPENDWATCH_CONFIG`` environment variable holding the TOML text itself
   (this is how GitHub Actions passes it in from a repository secret)
3. ``config.toml`` next to the package

Secrets (bot token, API keys) always come from environment variables.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

DEFAULT_PATH = Path(__file__).resolve().parent.parent / "config.toml"


@dataclass
class Budget:
    key: str  # category key, e.g. "groceries"
    label: str
    period: str  # "week" or "month"
    limit: float
    warn_at: list[float] = field(default_factory=lambda: [0.8, 1.0])


@dataclass
class Trip:
    name: str
    start: date
    end: date
    budget: float


@dataclass
class Reminder:
    on: date
    text: str


@dataclass
class Account:
    key: str
    label: str
    kind: str = "everyday"  # everyday | savings | credit_card | loan
    basiq_id: str = ""
    match: str = ""  # substring of account number / name used to map Basiq accounts


@dataclass
class Config:
    timezone: str = "Australia/Sydney"
    lookback_days: int = 45
    accounts: list[Account] = field(default_factory=list)
    budgets: list[Budget] = field(default_factory=list)
    trips: list[Trip] = field(default_factory=list)
    reminders: list[Reminder] = field(default_factory=list)
    # alerts
    large_purchase: float = 150.0
    grocery_trip_nudge: int = 3
    bnpl_alert_from: date | None = None  # instant alert for any BNPL/Amex activity after this date
    card_watch_from: date | None = None  # alert when watched categories go on a credit card
    card_watch_categories: list[str] = field(default_factory=lambda: ["groceries", "eating_out", "shopping"])
    # schedule (local time)
    midweek_day: int = 2  # Monday=0 → Wednesday
    midweek_hour: int = 18
    summary_day: int = 6  # Sunday
    summary_hour: int = 19
    savings_check_day: int = 28
    # savings goal
    monthly_savings_target: float = 0.0
    one_off_above: float = 10000.0  # single deposits at or above this aren't counted as monthly saving
    house_goal: float = 0.0
    house_goal_date: date | None = None
    # extra categorisation and transfer rules (personal merchant names live here)
    extra_rules: dict[str, list[str]] = field(default_factory=dict)
    internal_patterns: list[str] = field(default_factory=list)

    def account(self, key: str) -> Account | None:
        return next((a for a in self.accounts if a.key == key), None)

    def accounts_of(self, kind: str) -> set[str]:
        return {a.key for a in self.accounts if a.kind == kind}


def _date(v) -> date | None:
    if v is None or v == "":
        return None
    if isinstance(v, date):
        return v
    return date.fromisoformat(str(v))


DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


def _day(v, default: int) -> int:
    if v is None:
        return default
    if isinstance(v, int):
        return v
    return DAYS.index(str(v).lower()[:3])


def parse(data: dict) -> Config:
    g = data.get("general", {})
    a = data.get("alerts", {})
    s = data.get("schedule", {})
    sv = data.get("savings", {})
    cfg = Config(
        timezone=g.get("timezone", "Australia/Sydney"),
        lookback_days=int(g.get("lookback_days", 45)),
        large_purchase=float(a.get("large_purchase", 150)),
        grocery_trip_nudge=int(a.get("grocery_trip_nudge", 3)),
        bnpl_alert_from=_date(a.get("bnpl_alert_from")),
        card_watch_from=_date(a.get("card_watch_from")),
        card_watch_categories=list(a.get("card_watch_categories", ["groceries", "eating_out", "shopping"])),
        midweek_day=_day(s.get("midweek_day"), 2),
        midweek_hour=int(s.get("midweek_hour", 18)),
        summary_day=_day(s.get("summary_day"), 6),
        summary_hour=int(s.get("summary_hour", 19)),
        savings_check_day=int(s.get("savings_check_day", 28)),
        monthly_savings_target=float(sv.get("monthly_target", 0)),
        one_off_above=float(sv.get("one_off_above", 10000)),
        house_goal=float(sv.get("house_goal", 0)),
        house_goal_date=_date(sv.get("house_goal_date")),
        extra_rules={k: list(v) for k, v in data.get("rules", {}).items()},
        internal_patterns=list(data.get("internal_transfers", {}).get("patterns", [])),
    )
    for key, acc in data.get("accounts", {}).items():
        cfg.accounts.append(
            Account(
                key=key,
                label=acc.get("label", key),
                kind=acc.get("kind", "everyday"),
                basiq_id=acc.get("basiq_id", ""),
                match=acc.get("match", ""),
            )
        )
    for key, b in data.get("budgets", {}).items():
        cfg.budgets.append(
            Budget(
                key=key,
                label=b.get("label", key.replace("_", " ").title()),
                period=b.get("period", "week"),
                limit=float(b["limit"]),
                warn_at=[float(x) for x in b.get("warn_at", [0.8, 1.0])],
            )
        )
    for t in data.get("trips", []):
        cfg.trips.append(Trip(t["name"], _date(t["start"]), _date(t["end"]), float(t.get("budget", 0))))
    for r in data.get("reminders", []):
        cfg.reminders.append(Reminder(_date(r["on"]), r["text"]))
    return cfg


def load(path: str | os.PathLike | None = None) -> Config:
    if path:
        return parse(tomllib.loads(Path(path).read_text()))
    env = os.environ.get("SPENDWATCH_CONFIG", "").strip()
    if env:
        return parse(tomllib.loads(env))
    if DEFAULT_PATH.exists():
        return parse(tomllib.loads(DEFAULT_PATH.read_text()))
    raise FileNotFoundError(
        "No config found. Copy config.example.toml to config.toml, or set SPENDWATCH_CONFIG."
    )
