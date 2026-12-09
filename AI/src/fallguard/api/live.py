"""HTTP/WebSocket routes for live monitoring and alert escalation."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool

from fallguard.api.schemas import AcknowledgeRequest, LiveStartRequest
from fallguard.config import AppConfig
from fallguard.live import (
    EventHub,
    LiveMonitor,
    SessionBusy,
    SourceNotAllowed,
    SourceUnavailable,
    list_video_files,
    resolve_source,
)
from fallguard.live.hub import Subscription
from fallguard.notifications import AlertService

BOUNDARY = "fallguardframe"


def register_live_routes(
    application: FastAPI,
    *,
    settings: AppConfig,
    monitor: LiveMonitor,
    hub: EventHub,
    alerts: AlertService,
    store: Any,
    base_dir: Path | None = None,
) -> None:
    def require_live() -> None:
        if not settings.live.enabled:
            raise HTTPException(status_code=503, detail="Live monitoring is disabled")

    @application.get("/v1/live/sources", tags=["live"])
    def live_sources() -> dict[str, Any]:
        require_live()
        return {
            "cameras": [0],
            "videos": list_video_files(settings.live, base_dir=base_dir),
            "allow_network_sources": settings.live.allow_network_sources,
        }

    @application.post("/v1/live/start", tags=["live"])
    def live_start(request: LiveStartRequest, http_request: Request) -> dict[str, Any]:
        require_live()
        options = {}
        if getattr(alerts.telegram, "centralized", False):
            token = http_request.headers.get("X-HealthGuard-Context", "")
            try:
                context = alerts.telegram.validate_context(token)
            except ValueError as error:
                raise HTTPException(status_code=403, detail=str(error)) from None
            request.person_id = context.get("elder_id") or f"group:{context['group_id']}"
            options["notification_context"] = token
        try:
            source = resolve_source(request.source, settings.live, base_dir=base_dir)
            return monitor.start(
                source,
                camera_id=request.camera_id,
                person_id=request.person_id,
                crop_right_half=request.urfd_preview,
                loop=request.loop,
                realtime=request.realtime,
                **options,
            )
        except SourceNotAllowed as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        except SessionBusy as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except SourceUnavailable as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @application.post("/v1/live/stop", tags=["live"])
    async def live_stop() -> dict[str, Any]:
        require_live()
        return await run_in_threadpool(monitor.stop)

    @application.get("/v1/live/status", tags=["live"])
    def live_status() -> dict[str, Any]:
        require_live()
        return {
            "session": monitor.status(),
            "escalations": alerts.manager.active(),
            **hub.snapshot(),
        }

    @application.get("/v1/live/frame.jpg", tags=["live"])
    def live_frame() -> Response:
        require_live()
        jpeg = monitor.latest_jpeg()
        if jpeg is None:
            raise HTTPException(status_code=404, detail="No live frame yet")
        return Response(jpeg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})

    @application.get("/v1/live/stream.mjpg", tags=["live"])
    async def live_stream() -> StreamingResponse:
        require_live()
        if monitor.latest_jpeg() is None and not monitor.running:
            raise HTTPException(status_code=404, detail="No live session")

        async def frames() -> Any:
            sequence = 0
            while True:
                new_sequence, jpeg = await run_in_threadpool(monitor.wait_for_frame, sequence, 1.0)
                if jpeg is not None and new_sequence > sequence:
                    sequence = new_sequence
                    yield (
                        f"--{BOUNDARY}\r\nContent-Type: image/jpeg\r\n"
                        f"Content-Length: {len(jpeg)}\r\n\r\n"
                    ).encode() + jpeg + b"\r\n"
                elif not monitor.running:
                    break

        return StreamingResponse(
            frames(),
            media_type=f"multipart/x-mixed-replace; boundary={BOUNDARY}",
            headers={"Cache-Control": "no-store"},
        )

    @application.websocket("/v1/live/ws")
    async def live_socket(websocket: WebSocket) -> None:
        await websocket.accept()
        if not settings.live.enabled:
            await websocket.close(code=1013)
            return
        subscription = hub.subscribe(asyncio.get_running_loop())
        try:
            await websocket.send_json(
                {
                    "type": "hello",
                    "session": monitor.status(),
                    "escalations": alerts.manager.active(),
                    **hub.snapshot(),
                }
            )
            await _pump(websocket, subscription)
        except WebSocketDisconnect:
            pass
        finally:
            hub.unsubscribe(subscription)

    @application.get("/v1/escalations", tags=["alerts"])
    def escalations() -> dict[str, Any]:
        return {
            "enabled": settings.escalation.enabled,
            "steps": [step.model_dump() for step in settings.escalation.steps],
            "active": alerts.manager.active(),
        }

    @application.post("/v1/events/{event_id}/acknowledge", tags=["alerts"])
    def acknowledge(event_id: str, request: AcknowledgeRequest) -> dict[str, Any]:
        event = alerts.acknowledge(event_id, status=request.resolution, by=request.by)
        if event is None:
            raise HTTPException(status_code=404, detail="Event not found")
        return event


async def _pump(websocket: WebSocket, subscription: Subscription) -> None:
    """Forward hub messages until the client disconnects."""

    receiver = asyncio.ensure_future(websocket.receive())
    getter = asyncio.ensure_future(subscription.queue.get())
    try:
        while True:
            done, _ = await asyncio.wait({receiver, getter}, return_when=asyncio.FIRST_COMPLETED)
            if receiver in done:
                if receiver.result().get("type") == "websocket.disconnect":
                    return
                receiver = asyncio.ensure_future(websocket.receive())
            if getter in done:
                await websocket.send_json(getter.result())
                getter = asyncio.ensure_future(subscription.queue.get())
    finally:
        receiver.cancel()
        getter.cancel()
