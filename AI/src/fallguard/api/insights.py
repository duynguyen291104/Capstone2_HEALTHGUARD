"""HTTP routes for analytics, event timelines, the chatbot and their pages."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

from fallguard.analysis import insights
from fallguard.api.healthguard_ui import healthguard_ui
from fallguard.chat import ChatEngine
from fallguard.chat.engine import MAX_MESSAGE_CHARS
from fallguard.db.store import SqlStore


class ChatRequest(BaseModel):
    message: str = Field(max_length=MAX_MESSAGE_CHARS)
    event_id: str | None = Field(default=None, max_length=128, description="The event the user is looking at")


def register_insight_routes(
    application: FastAPI,
    *,
    store: SqlStore,
) -> None:
    engine = ChatEngine(store)

    # -- pages -----------------------------------------------------------------------
    @application.get("/ask", include_in_schema=False)
    def ask_page() -> RedirectResponse:
        return RedirectResponse(healthguard_ui("/giam-sat/hoi-dap"), status_code=307)

    @application.get("/analytics", include_in_schema=False)
    def analytics_page() -> RedirectResponse:
        return RedirectResponse(healthguard_ui("/giam-sat/phan-tich"), status_code=307)

    @application.get("/event/{event_id}", include_in_schema=False)
    def event_page(event_id: str) -> RedirectResponse:
        return RedirectResponse(
            healthguard_ui("/giam-sat/phan-tich", event_id=event_id),
            status_code=307,
        )

    # -- API --------------------------------------------------------------------------
    @application.post("/v1/chat", tags=["chat"])
    def chat(request: ChatRequest) -> dict[str, Any]:
        return engine.answer(request.message, event_id=request.event_id).to_dict()

    @application.get("/v1/analytics/overview", tags=["analytics"])
    def analytics_overview(
        hours: int = Query(default=24, ge=1, le=24 * 365),
        bucket: str | None = Query(default=None, pattern="^(hour|day)$"),
    ) -> dict[str, Any]:
        now = datetime.now(UTC)
        chosen = bucket or ("day" if hours > 72 else "hour")
        return insights.overview(store, since=now - timedelta(hours=hours), until=now, bucket=chosen)

    @application.get("/v1/events/{event_id}/timeline", tags=["events"])
    def event_timeline(event_id: str) -> dict[str, Any]:
        timeline = insights.event_timeline(store, event_id)
        if timeline is None:
            raise HTTPException(status_code=404, detail="Event not found")
        return timeline
