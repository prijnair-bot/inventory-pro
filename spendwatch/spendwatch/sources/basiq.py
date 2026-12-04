"""Open Banking (Consumer Data Right) data via Basiq.

CommBank and NAB share data through the CDR. Basiq is an accredited data
recipient: you approve read-only access inside your bank's own app, and Basiq
exposes the transactions through its API. No bank passwords are stored here.

Needs these environment variables:
    BASIQ_API_KEY   the API key from the Basiq dashboard
    BASIQ_USER_ID   the Basiq user created with ``python -m spendwatch basiq-connect``

API reference: https://api.basiq.io/reference (API version 3.0).
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime

from ..config import Config
from ..models import Transaction

BASE = "https://au-api.basiq.io"
VERSION = "3.0"


class BasiqError(RuntimeError):
    pass


class Basiq:
    def __init__(self, api_key: str | None = None, user_id: str | None = None):
        self.api_key = api_key or os.environ.get("BASIQ_API_KEY", "")
        self.user_id = user_id or os.environ.get("BASIQ_USER_ID", "")
        if not self.api_key:
            raise BasiqError("BASIQ_API_KEY is not set")
        self._token: str | None = None

    # -- HTTP -------------------------------------------------------------
    def _request(self, method: str, path: str, body=None, token: str | None = None, form: bool = False):
        url = path if path.startswith("http") else BASE + path
        headers = {"basiq-version": VERSION, "Accept": "application/json"}
        data = None
        if body is not None:
            if form:
                data = urllib.parse.urlencode(body).encode()
                headers["Content-Type"] = "application/x-www-form-urlencoded"
            else:
                data = json.dumps(body).encode()
                headers["Content-Type"] = "application/json"
        headers["Authorization"] = token or f"Bearer {self.token()}"
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                raw = r.read()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")[:300]
            raise BasiqError(f"Basiq {method} {path} failed: HTTP {e.code} {detail}") from None

    def token(self, scope: str = "SERVER_ACCESS", user_id: str | None = None) -> str:
        if scope == "SERVER_ACCESS" and self._token:
            return self._token
        key = self.api_key  # the dashboard key is used as-is in the Basic header
        body = {"scope": scope}
        if user_id:
            body["userId"] = user_id
        res = self._request("POST", "/token", body, token=f"Basic {key}", form=True)
        tok = res["access_token"]
        if scope == "SERVER_ACCESS":
            self._token = tok
        return tok

    # -- setup ------------------------------------------------------------
    def create_user(self, email: str, mobile: str = "") -> str:
        body = {"email": email}
        if mobile:
            body["mobile"] = mobile
        return self._request("POST", "/users", body)["id"]

    def consent_link(self, user_id: str) -> str:
        """Link to open on a phone to connect a bank (CommBank, NAB) via CDR."""
        client = self.token("CLIENT_ACCESS", user_id)
        return f"https://consent.basiq.io/home?token={client}"

    # -- data -------------------------------------------------------------
    def refresh(self) -> None:
        """Ask Basiq to pull fresh data from the banks (asynchronous)."""
        try:
            self._request("POST", f"/users/{self.user_id}/connections/refresh", {})
        except BasiqError:
            pass  # a failed refresh is not fatal; we still read the latest data held

    def accounts(self) -> list[dict]:
        return self._request("GET", f"/users/{self.user_id}/accounts").get("data", [])

    def transactions(self, since: date) -> list[dict]:
        flt = urllib.parse.quote(f"transaction.postDate.gteq('{since.isoformat()}')")
        url = f"/users/{self.user_id}/transactions?limit=500&filter={flt}"
        out: list[dict] = []
        while url:
            page = self._request("GET", url)
            out += page.get("data", [])
            nxt = (page.get("links") or {}).get("next")
            url = nxt if nxt and nxt != url else None
        return out


def _parse_date(v: str | None) -> date | None:
    if not v:
        return None
    return datetime.fromisoformat(v.replace("Z", "+00:00")).date()


def _hint(tx: dict) -> str:
    parts = []
    sub = tx.get("subClass") or {}
    if isinstance(sub, dict) and sub.get("title"):
        parts.append(sub["title"])
    enrich = tx.get("enrich") or {}
    cat = (enrich.get("category") or {}).get("anzsic") or {}
    for level in ("class", "subdivision", "division"):
        title = (cat.get(level) or {}).get("title")
        if title:
            parts.append(title)
            break
    return " / ".join(parts)


def _merchant(tx: dict) -> str:
    m = ((tx.get("enrich") or {}).get("merchant") or {}).get("businessName")
    return m or ""


def map_accounts(cfg: Config, accounts: list[dict]) -> dict[str, str]:
    """Map Basiq account ids → config account keys (by basiq_id, or `match` text)."""
    out: dict[str, str] = {}
    for a in accounts:
        hay = " ".join(str(a.get(k, "")) for k in ("accountNo", "name", "id"))
        for acc in cfg.accounts:
            if (acc.basiq_id and acc.basiq_id == a.get("id")) or (acc.match and acc.match in hay):
                out[a["id"]] = acc.key
                break
        else:
            out[a["id"]] = a.get("name") or a["id"]
    return out


def balances(cfg: Config, accounts: list[dict]) -> dict[str, float]:
    ids = map_accounts(cfg, accounts)
    out: dict[str, float] = {}
    for a in accounts:
        try:
            out[ids[a["id"]]] = float(a.get("balance") or 0)
        except (TypeError, ValueError):
            pass
    return out


def fetch(cfg: Config, since: date, client: Basiq | None = None, refresh: bool = True) -> tuple[list[Transaction], dict[str, float]]:
    client = client or Basiq()
    if refresh:
        client.refresh()
    accts = client.accounts()
    ids = map_accounts(cfg, accts)
    txns = []
    for tx in client.transactions(since):
        d = _parse_date(tx.get("transactionDate")) or _parse_date(tx.get("postDate"))
        if not d:
            continue
        txns.append(
            Transaction(
                id=tx["id"],
                date=d,
                amount=float(tx.get("amount") or 0),
                description=tx.get("description", ""),
                account=ids.get(tx.get("account", ""), tx.get("account", "")),
                merchant=_merchant(tx),
                hint=_hint(tx),
                pending=tx.get("status") == "pending",
                extra={"class": tx.get("class", "")},
            )
        )
    return txns, balances(cfg, accts)
