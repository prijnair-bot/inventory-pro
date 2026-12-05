"""Deliver messages to a Telegram group (both partners in one chat)."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request

LIMIT = 4000  # Telegram allows 4096 characters per message


class Console:
    def send(self, text: str) -> None:
        print(text)
        print("-" * 40)


class Telegram:
    """Sends to one or more chats. TELEGRAM_CHAT_ID may hold several ids, comma-separated."""

    def __init__(self, token: str | None = None, chat_ids: str | None = None, require_chat: bool = True):
        self.token = token or os.environ.get("TELEGRAM_BOT_TOKEN", "")
        ids = chat_ids or os.environ.get("TELEGRAM_CHAT_ID", "")
        self.chat_ids = [c.strip() for c in ids.split(",") if c.strip()]
        if not self.token:
            raise RuntimeError("TELEGRAM_BOT_TOKEN must be set")
        if require_chat and not self.chat_ids:
            raise RuntimeError("TELEGRAM_CHAT_ID must be set (run `python -m spendwatch telegram-setup`)")

    def _post(self, method: str, payload: dict) -> dict:
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{self.token}/{method}",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            # Never echo the URL: it contains the bot token.
            raise RuntimeError(f"Telegram {method} failed: HTTP {e.code} {e.read()[:200]!r}") from None

    def send(self, text: str) -> None:
        chunks = [text[i : i + LIMIT] for i in range(0, len(text), LIMIT)] or [""]
        for chat in self.chat_ids:
            for chunk in chunks:
                self._post("sendMessage", {"chat_id": chat, "text": chunk, "disable_web_page_preview": True})

    def send_to(self, chat_id, text: str) -> None:
        chunks = [text[i : i + LIMIT] for i in range(0, len(text), LIMIT)] or [""]
        for chunk in chunks:
            self._post("sendMessage", {"chat_id": chat_id, "text": chunk, "disable_web_page_preview": True})

    def download(self, file_id: str, max_bytes: int = 5_000_000) -> bytes:
        """The contents of a file sent to the bot (getFile, then the file URL)."""
        info = self._post("getFile", {"file_id": file_id}).get("result") or {}
        path = info.get("file_path")
        if not path:
            raise RuntimeError("Telegram getFile returned no file path")
        url = f"https://api.telegram.org/file/bot{self.token}/{urllib.parse.quote(path)}"
        try:
            with urllib.request.urlopen(url, timeout=60) as r:
                data = r.read(max_bytes + 1)
        except Exception as e:
            # Never echo the URL or the error text: the URL contains the bot token.
            raise RuntimeError(f"Telegram file download failed ({type(e).__name__})") from None
        if len(data) > max_bytes:
            raise RuntimeError("Telegram file is too large")
        return data

    def allowed(self, chat_id, user_id=None) -> bool:
        """Only the household gets answers: the alert chat(s), or private chats with the
        Telegram user ids listed in TELEGRAM_ALLOWED_USERS (comma-separated)."""
        users = {u.strip() for u in os.environ.get("TELEGRAM_ALLOWED_USERS", "").split(",") if u.strip()}
        return str(chat_id) in self.chat_ids or (user_id is not None and str(user_id) in users)

    def updates(self, offset: int | None = None, wait: int = 0) -> list[dict]:
        payload = {"timeout": wait, "allowed_updates": ["message"]}
        if offset is not None:
            payload["offset"] = offset
        return self._post("getUpdates", payload).get("result", [])

    def recent_chats(self) -> list[tuple[str, str]]:
        """Chats that have messaged the bot recently: used once during setup to find the chat id."""
        res = self._post("getUpdates", {})
        found = {}
        for u in res.get("result", []):
            msg = u.get("message") or u.get("my_chat_member") or {}
            chat = msg.get("chat") or {}
            if chat:
                found[str(chat["id"])] = chat.get("title") or chat.get("first_name") or ""
        return list(found.items())
