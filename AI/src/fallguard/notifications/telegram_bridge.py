"""Forward account-link messages to HealthGuard while AI handles fall buttons."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import httpx


class TelegramLinkForwarder:
    def __init__(self, url: str, secret: str) -> None:
        self.url = url
        self._secret = secret

    def __call__(self, update: Mapping[str, Any]) -> None:
        with httpx.Client(timeout=10, trust_env=False) as client:
            response = client.post(
                self.url, json=dict(update),
                headers={"X-Telegram-Bot-Api-Secret-Token": self._secret},
            )
            response.raise_for_status()
