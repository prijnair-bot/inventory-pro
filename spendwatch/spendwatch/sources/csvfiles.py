"""Read bank CSV exports (CommBank NetBank / app, NAB internet banking).

Used for the offline ``report`` command, for back-testing alerts against past
months, and as a fallback when Open Banking is not connected.
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
from datetime import date, datetime
from pathlib import Path

from ..models import Transaction


def _id(*parts) -> str:
    return hashlib.sha1("|".join(str(p) for p in parts).encode()).hexdigest()[:16]


def _date(s: str) -> date:
    s = s.strip()
    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d %b %y", "%d %b %Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    # NAB writes e.g. "30 Sept 26", "09 July 26"
    parts = s.split()
    if len(parts) == 3:
        return _date(f"{parts[0]} {parts[1][:3]} {parts[2]}")
    raise ValueError(f"Unrecognised date: {s!r}")


_CARD_DATE = re.compile(r"\b(?:V\d{4}|POS)\s+(\d{2})/(\d{2})\b")
_VALUE_DATE = re.compile(r"Value Date:\s*(\d{2})/(\d{2})/(\d{4})")


def purchase_date(posted: date, desc: str) -> date:
    """Banks list card purchases by the day they posted; the description often holds
    the day they happened ("V5069 25/10 COLES…", "Value Date: 24/10/2026"). Use that."""
    m = _VALUE_DATE.search(desc)
    if m:
        try:
            return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        except ValueError:
            return posted
    m = _CARD_DATE.search(desc)
    if m:
        dd, mm = int(m.group(1)), int(m.group(2))
        year = posted.year - 1 if mm > posted.month else posted.year
        try:
            d = date(year, mm, dd)
        except ValueError:
            return posted
        if 0 <= (posted - d).days <= 10:
            return d
    return posted


def _num(s: str) -> float:
    return float(str(s).replace("$", "").replace(",", "").strip() or 0)


def read(path: str | Path, account: str) -> list[Transaction]:
    text = Path(path).read_text(encoding="utf-8-sig")
    rows = list(csv.reader(io.StringIO(text)))
    rows = [r for r in rows if any(c.strip() for c in r)]
    if not rows:
        return []
    head = [c.strip().lower() for c in rows[0]]
    out: list[Transaction] = []
    seen: dict[str, int] = {}

    def add(d, amt, desc, merchant="", hint="", bal=""):
        base = _id(account, d, amt, desc, bal)
        n = seen.get(base, 0)
        seen[base] = n + 1
        out.append(
            Transaction(
                id=base if n == 0 else f"{base}-{n}",
                date=purchase_date(d, desc),
                amount=amt,
                description=desc.strip(),
                account=account,
                merchant=merchant.strip(),
                hint=hint.strip(),
            )
        )

    if "transaction details" in head and "merchant name" in head:  # NAB
        i = {k: head.index(k) for k in ("date", "amount", "transaction details", "category", "merchant name", "balance")}
        for r in rows[1:]:
            add(_date(r[i["date"]]), _num(r[i["amount"]]), r[i["transaction details"]], r[i["merchant name"]], r[i["category"]], r[i["balance"]])
    elif "description" in head and "amount" in head:  # CommBank app style with header
        i = {k: head.index(k) for k in head}
        dk = next(k for k in head if "date" in k)
        for r in rows[1:]:
            add(_date(r[i[dk]]), _num(r[i["amount"]]), r[i["description"]], bal=r[i.get("balance", 0)] if "balance" in i else "")
    else:  # CommBank NetBank export: date, amount, description, balance (no header)
        for r in rows:
            add(_date(r[0]), _num(r[1]), r[2], bal=r[3] if len(r) > 3 else "")
    return out


def read_many(specs: list[str]) -> list[Transaction]:
    """specs are ``path`` or ``path:account_key`` strings."""
    txns: list[Transaction] = []
    for spec in specs:
        path, acct = spec, ""
        if ":" in spec and not Path(spec).exists():
            path, _, acct = spec.rpartition(":")
        txns += read(path, acct or Path(path).stem)
    return txns
