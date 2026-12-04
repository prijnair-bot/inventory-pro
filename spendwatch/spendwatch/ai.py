"""Optional AI layer (Claude Haiku 5.5 by default, the low-cost model).

It writes short, friendly replies from a snapshot of numbers the program has
already calculated (see facts.py). It must not do arithmetic of its own or
invent figures; if the AI is unavailable, the bot falls back to plain replies.

Needs ANTHROPIC_API_KEY. Set a monthly spend limit on the key in the Anthropic
Console as a safety cap.
"""

from __future__ import annotations

import json
import os

SYSTEM = """You are the money assistant in a Telegram chat for a couple in Sydney, Australia. \
They are paying off small debts, sticking to a household budget and saving for a house deposit.

Rules:
- Use only the numbers in the FACTS JSON. Never calculate new totals, estimate, or invent figures. \
If the facts don't answer the question, say what is missing.
- Amounts are Australian dollars. Write them like $1,234.
- Keep replies short: at most 90 words, plain text, no tables or markdown headings. One emoji at most.
- Be warm and direct, never preachy. Talk to them as "you".
- On investing (gold, shares, ETFs): only ever point to "free_to_invest_now" and "suggested_split". \
Never suggest using the emergency fund, trip money or house deposit. You give general information \
from their own rules, not personal financial advice; don't recommend specific products.
- Reply in {language}."""


class AI:
    def __init__(self, cfg, client=None):
        self.cfg = cfg
        self.model = cfg.ai_model
        self._client = client
        key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
        # "none" lets the Firebase secret exist without turning the AI on
        self.enabled = cfg.ai_enabled and (client is not None or (bool(key) and key.lower() != "none"))

    def client(self):
        if self._client is None:
            import anthropic  # imported lazily: the rest of the program runs without it

            self._client = anthropic.Anthropic(timeout=30.0)
        return self._client

    def _ask(self, prompt: str, facts: dict) -> str | None:
        if not self.enabled:
            return None
        try:
            import anthropic

            errors = (anthropic.APIStatusError, anthropic.APIConnectionError)
        except ImportError:
            errors = (Exception,)
        try:
            response = self.client().messages.create(
                model=self.model,
                max_tokens=2000,
                output_config={"effort": "low"},
                system=SYSTEM.format(language=self.cfg.ai_language),
                messages=[{
                    "role": "user",
                    "content": f"FACTS:\n{json.dumps(facts, ensure_ascii=False)}\n\n{prompt}",
                }],
            )
        except errors:
            return None
        if response.stop_reason == "refusal":
            return None
        text = "".join(b.text for b in response.content if b.type == "text").strip()
        return text or None

    def answer(self, question: str, facts: dict) -> str | None:
        return self._ask(f"QUESTION: {question}", facts)

    def tip(self, facts: dict) -> str | None:
        return self._ask(
            "Write ONE short, practical suggestion (max 30 words) for the coming week, based on where "
            "the budgets and spending stand. No greeting.",
            facts,
        )
