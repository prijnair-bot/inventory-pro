from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date


@dataclass
class Transaction:
    id: str
    date: date
    amount: float  # negative = money out, positive = money in
    description: str
    account: str  # account key, e.g. "joint_everyday"
    merchant: str = ""
    hint: str = ""  # category hint from the data source (bank / Basiq), may be empty
    pending: bool = False
    category: str = ""
    internal: bool = False  # transfer between the household's own accounts
    extra: dict = field(default_factory=dict)

    @property
    def spend(self) -> float:
        """Positive amount spent (0 for money in)."""
        return -self.amount if self.amount < 0 else 0.0

    @property
    def text(self) -> str:
        return " ".join(p for p in (self.description, self.merchant) if p)
