"""Recurring money events: pay days and bills."""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date, timedelta

DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


@dataclass
class Recurring:
    name: str
    amount: float
    every: str = "month"  # week | fortnight | month
    weekday: int = 0  # for week / fortnight (Monday=0)
    day: int = 1  # for month (clamped to the month's last day)
    anchor: date | None = None  # a known date of a fortnightly event

    def occurs_on(self, d: date) -> bool:
        if self.every == "week":
            return d.weekday() == self.weekday
        if self.every == "fortnight":
            if self.anchor is None:
                return d.weekday() == self.weekday
            return (d - self.anchor).days % 14 == 0
        last = calendar.monthrange(d.year, d.month)[1]
        return d.day == min(self.day, last)

    def between(self, start: date, end: date) -> list[date]:
        """Dates from start to end, both included."""
        out, d = [], start
        while d <= end:
            if self.occurs_on(d):
                out.append(d)
            d += timedelta(days=1)
        return out

    def next_after(self, d: date, limit_days: int = 62) -> date | None:
        for i in range(1, limit_days + 1):
            if self.occurs_on(d + timedelta(days=i)):
                return d + timedelta(days=i)
        return None

    def monthly_amount(self) -> float:
        return {"week": self.amount * 52 / 12, "fortnight": self.amount * 26 / 12}.get(self.every, self.amount)


def parse(item: dict) -> Recurring:
    every = item.get("every", "month")
    wd = item.get("weekday", "mon")
    anchor = item.get("anchor")
    return Recurring(
        name=item["name"],
        amount=float(item["amount"]),
        every=every,
        weekday=wd if isinstance(wd, int) else DAYS.index(str(wd).lower()[:3]),
        day=int(item.get("day", 1)),
        anchor=anchor if isinstance(anchor, date) or anchor is None else date.fromisoformat(str(anchor)),
    )
