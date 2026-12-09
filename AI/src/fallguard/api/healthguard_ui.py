"""Canonical HealthGuard UI links for the API-only FallGuard service."""

from __future__ import annotations

import os
from urllib.parse import quote


def healthguard_ui(path: str, *, event_id: str | None = None, call_id: str | None = None) -> str:
    base = os.getenv("HEALTHGUARD_UI_URL", "http://localhost:3000").rstrip("/")
    target = f"{base}{path}"
    if event_id is not None:
        return f"{target}?event={quote(event_id, safe='')}"
    if call_id is not None:
        return f"{target}?call={quote(call_id, safe='')}"
    return target
