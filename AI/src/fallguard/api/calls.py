"""Routes for one-tap video calls: REST control, WebSocket signalling, device channel.

Access model (the API itself has no login):

* **Operator actions** (start a call, read history) need ``X-API-Key`` when
  ``FALLGUARD_API_KEY`` is set; otherwise they are limited to loopback clients.
  Behind a reverse proxy every client looks like loopback, so set the key there.
* **Telegram link**: a signed, short-lived *start token* bound to one event lets a
  remote caregiver start the call for that event only.
* **Participants** hold signed *join tokens* bound to one call and one role.
* **The home device** authenticates with ``FALLGUARD_HOME_DEVICE_TOKEN`` (or loopback).
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import json
import logging
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

from fallguard.api.healthguard_ui import healthguard_ui
from fallguard.calls import (
    ACTIVE,
    CallBusy,
    CallManager,
    CallRooms,
    InvalidTransition,
    Member,
    TokenError,
    UnknownCall,
)
from fallguard.calls.rooms import MAX_SIGNAL_BYTES, RELAYED
from fallguard.config import AppConfig
from fallguard.live import EventHub

LOGGER = logging.getLogger(__name__)
LOOPBACK = frozenset({"127.0.0.1", "::1", "localhost"})


@dataclass(slots=True)
class CallSecurity:
    api_key: str | None = None
    device_token: str | None = None
    public_url: str | None = None
    turn_urls: tuple[str, ...] = ()
    turn_username: str | None = None
    turn_credential: str | None = None

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> CallSecurity:
        def clean(name: str) -> str | None:
            value = (env.get(name) or "").strip()
            return value or None

        public = clean("FALLGUARD_PUBLIC_URL")
        turn = clean("FALLGUARD_TURN_URL")
        return cls(
            api_key=clean("FALLGUARD_API_KEY"),
            device_token=clean("FALLGUARD_HOME_DEVICE_TOKEN"),
            public_url=public.rstrip("/") if public else None,
            turn_urls=tuple(u.strip() for u in turn.split(",") if u.strip()) if turn else (),
            turn_username=clean("FALLGUARD_TURN_USERNAME"),
            turn_credential=clean("FALLGUARD_TURN_CREDENTIAL"),
        )


class CallCreateRequest(BaseModel):
    event_id: str = Field(min_length=1, max_length=256)
    start_token: str | None = Field(default=None, max_length=2048)


def register_call_routes(
    application: FastAPI,
    *,
    settings: AppConfig,
    manager: CallManager,
    rooms: CallRooms,
    store: Any,
    hub: EventHub,
    alerts: Any,
    security: CallSecurity,
) -> None:
    calls_config = settings.calls

    def require_enabled() -> None:
        if not calls_config.enabled:
            raise HTTPException(status_code=503, detail="Video calls are disabled")

    def client_is_loopback(host: str | None) -> bool:
        return (host or "") in LOOPBACK

    def context(connection: Request | WebSocket) -> dict[str, str]:
        return connection.scope.get("state", {}).get("healthguard", {})

    def call_group(caller: str | None) -> str | None:
        return caller.split(":", 1)[0] if caller and ":" in caller else None

    def operator_allowed(request: Request) -> bool:
        if context(request):
            return context(request).get("role") == "OWNER"
        if security.api_key:
            return hmac.compare_digest(request.headers.get("x-api-key", ""), security.api_key)
        return client_is_loopback(request.client.host if request.client else None)

    def require_operator(request: Request) -> None:
        require_enabled()
        if not operator_allowed(request):
            raise HTTPException(status_code=403, detail="Operator access required")

    def participant(request: Request, call_id: str, roles: tuple[str, ...]) -> str:
        """Validate ``X-Call-Token`` for this call and return the caller's role."""

        require_enabled()
        try:
            claims = manager.signer.verify(
                request.headers.get("x-call-token", ""),
                kind="join",
                subject=call_id,
                roles=roles,
            )
        except TokenError as error:
            raise HTTPException(status_code=401, detail=f"Invalid call token: {error}") from error
        return claims.role

    def home_token(call_id: str) -> str:
        return manager.join_token(call_id, "home")

    # -- state fan-out ---------------------------------------------------------------
    notify_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="fg-call-notify")

    def notify_unanswered(event_id: str, status: str) -> None:
        try:
            alerts.notify_call_unanswered(event_id, status)
        except Exception:  # pragma: no cover - never break the call state machine
            LOGGER.exception("Could not report the unanswered call")

    def on_call_event(kind: str, call: dict[str, Any]) -> None:
        call_id = call["call_id"]
        message = {"type": "state", "call": call}
        rooms.broadcast(call_id, message)
        hub.publish({"type": "call", "call": call})
        if kind == "created":
            rooms.push_to_devices(
                {"type": "incoming", "call": call, "join_token": home_token(call_id)},
                group_id=call_group(call.get("caller")),
            )
        elif call["status"] != "RINGING":
            rooms.push_to_devices(
                {"type": "call_closed", "call_id": call_id, "status": call["status"], "call": call},
                group_id=call_group(call.get("caller")),
            )
        if call["status"] in {"MISSED", "DECLINED"}:
            # Telegram can take seconds; keep it off the request (and the expiry) thread.
            notify_executor.submit(notify_unanswered, call["event_id"], call["status"])

    manager.add_listener(on_call_event)
    application.state.call_notify_executor = notify_executor

    # -- pages -----------------------------------------------------------------------
    @application.get("/call/{call_id}", include_in_schema=False)
    def call_page(call_id: str) -> RedirectResponse:
        return RedirectResponse(
            healthguard_ui("/giam-sat/thiet-bi-tai-nha", call_id=call_id),
            status_code=307,
        )

    @application.get("/home", include_in_schema=False)
    def home_page() -> RedirectResponse:
        return RedirectResponse(healthguard_ui("/giam-sat/thiet-bi-tai-nha"), status_code=307)

    # -- REST ------------------------------------------------------------------------
    @application.get("/v1/calls/status", tags=["calls"])
    def calls_status(request: Request) -> dict[str, Any]:
        require_operator(request)
        open_call = manager.open_call()
        group_id = context(request).get("group_id")
        if open_call and group_id and call_group(open_call.caller) != group_id:
            open_call = None
        return {
            "enabled": True,
            "devices_online": rooms.devices_online_for(group_id),
            "open_call": open_call.public() if open_call else None,
            "public_url_configured": bool(security.public_url),
        }

    @application.get("/v1/calls/history", tags=["calls"])
    def calls_history(request: Request, limit: int = Query(default=20, ge=1, le=500)) -> dict[str, Any]:
        require_enabled()
        if context(request).get("role") != "CAREGIVER":
            require_operator(request)
        group_id = context(request).get("group_id")
        return {"items": manager.history(limit, group_id=group_id)}

    @application.post("/v1/calls", tags=["calls"])
    def create_call(request: Request, body: CallCreateRequest) -> dict[str, Any]:
        require_enabled()
        allowed = operator_allowed(request)
        if not allowed and body.start_token:
            try:
                manager.signer.verify(body.start_token, kind="start", subject=body.event_id)
                allowed = True
            except TokenError as error:
                raise HTTPException(status_code=401, detail=f"Invalid start token: {error}") from error
        if not allowed:
            raise HTTPException(status_code=403, detail="Operator access or a start token is required")
        if store.get_event(body.event_id) is None:
            raise HTTPException(status_code=404, detail="Event not found")
        try:
            group_id = context(request).get("group_id")
            caller = f"{group_id}:owner" if group_id else "caregiver"
            call, reused = manager.create(body.event_id, caller=caller)
            if group_id and call_group(call.caller) != group_id:
                raise HTTPException(status_code=403, detail="Call belongs to another care group")
        except CallBusy as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        token = manager.join_token(call.call_id, "caregiver")
        return {
            "call": call.public(),
            "reused": reused,
            "device_online": rooms.devices_online_for(context(request).get("group_id")) > 0,
            "join_token": token,
            "caregiver_url": f"/call/{call.call_id}#t={token}",
        }

    @application.get("/v1/calls/{call_id}", tags=["calls"])
    def get_call(request: Request, call_id: str) -> dict[str, Any]:
        participant(request, call_id, ("caregiver", "home"))
        call = manager.get(call_id)
        if call is None:
            raise HTTPException(status_code=404, detail="Call not found")
        return call.public()

    @application.get("/v1/calls/{call_id}/ice", tags=["calls"])
    def call_ice(request: Request, call_id: str) -> dict[str, Any]:
        participant(request, call_id, ("caregiver", "home"))
        servers: list[dict[str, Any]] = []
        if calls_config.stun_urls:
            servers.append({"urls": list(calls_config.stun_urls)})
        if security.turn_urls and security.turn_username and security.turn_credential:
            servers.append(
                {
                    "urls": list(security.turn_urls),
                    "username": security.turn_username,
                    "credential": security.turn_credential,
                }
            )
        return {"iceServers": servers}

    def transition(action: str, request: Request, call_id: str, roles: tuple[str, ...]) -> dict[str, Any]:
        role = participant(request, call_id, roles)
        try:
            if action == "accept":
                call = manager.accept(call_id)
            elif action == "decline":
                call = manager.decline(call_id)
            else:
                call = manager.hangup(call_id, role)
        except UnknownCall as error:
            raise HTTPException(status_code=404, detail="Call not found") from error
        except InvalidTransition as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        return call.public()

    @application.post("/v1/calls/{call_id}/accept", tags=["calls"])
    def accept_call(request: Request, call_id: str) -> dict[str, Any]:
        return transition("accept", request, call_id, ("home",))

    @application.post("/v1/calls/{call_id}/decline", tags=["calls"])
    def decline_call(request: Request, call_id: str) -> dict[str, Any]:
        return transition("decline", request, call_id, ("home",))

    @application.post("/v1/calls/{call_id}/hangup", tags=["calls"])
    def hangup_call(request: Request, call_id: str) -> dict[str, Any]:
        return transition("hangup", request, call_id, ("caregiver", "home"))

    # -- WebSocket: signalling for one call -----------------------------------------
    @application.websocket("/v1/calls/ws")
    async def call_socket(websocket: WebSocket, call_id: str = "", token: str = "") -> None:
        await websocket.accept()
        try:
            if not calls_config.enabled:
                raise TokenError("calls disabled")
            role = manager.signer.verify(
                token, kind="join", subject=call_id, roles=("caregiver", "home")
            ).role
        except TokenError:
            await websocket.close(code=4401)
            return
        call = manager.get(call_id)
        if call is None or not call.open:
            await websocket.send_json(
                {"type": "state", "call": call.public()} if call else {"type": "error", "code": "unknown_call"}
            )
            await websocket.close(code=4404)
            return

        member = Member(asyncio.get_running_loop())
        manager.adopt(call_id)
        replaced = rooms.join(call_id, role, member)
        if replaced is not None:
            replaced.push({"type": "replaced"})
        await websocket.send_json(
            {"type": "joined", "role": role, "call": call.public(), "peers": rooms.peers(call_id)}
        )
        rooms.send_to_peer(call_id, role, {"type": "peer_joined", "role": role})

        async def handle(text: str) -> None:
            if len(text) > MAX_SIGNAL_BYTES:
                member.push({"type": "error", "code": "too_large"})
                return
            try:
                message = json.loads(text)
                kind = message["type"]
            except (ValueError, KeyError, TypeError):
                member.push({"type": "error", "code": "bad_message"})
                return
            current = manager.get(call_id)
            if kind in RELAYED:
                if current is None or current.status != ACTIVE:
                    member.push({"type": "error", "code": "not_active"})
                    return
                rooms.send_to_peer(call_id, role, {**message, "from": role})
            elif kind == "connected":
                manager.mark_media_connected(call_id)
            elif kind == "bye":
                with contextlib.suppress(InvalidTransition, UnknownCall):
                    manager.hangup(call_id, role)

        try:
            await _serve(websocket, member, handle)
        except (WebSocketDisconnect, RuntimeError):
            pass  # the client vanished (RuntimeError: send after the close frame)
        finally:
            removed, empty = rooms.leave(call_id, role, member)
            if removed:
                rooms.send_to_peer(call_id, role, {"type": "peer_left", "role": role})
            if empty:
                # Media is peer-to-peer, so a signalling blip must not kill the call:
                # start the grace period; the expiry runner fails it if nobody returns.
                manager.orphan(call_id)

    # -- WebSocket: the device in the monitored room ----------------------------------
    @application.websocket("/v1/calls/device/ws")
    async def device_socket(websocket: WebSocket, token: str = "") -> None:
        await websocket.accept()
        if context(websocket):
            allowed = context(websocket).get("role") == "CAREGIVER"
        elif security.device_token:
            allowed = hmac.compare_digest(token, security.device_token)
        else:
            allowed = client_is_loopback(websocket.client.host if websocket.client else None)
        if not calls_config.enabled or not allowed:
            await websocket.close(code=4401)
            return
        member = Member(asyncio.get_running_loop())
        device_id = uuid4().hex
        group_id = context(websocket).get("group_id")
        rooms.register_device(device_id, member, group_id=group_id)
        hub.publish({"type": "devices", "online": rooms.devices_online})
        try:
            await websocket.send_json(
                {
                    "type": "hello",
                    "missed": [c for c in manager.history(100, group_id=group_id)
                               if c["status"] == "MISSED"
                               and (not group_id or call_group(c.get("caller")) == group_id)],
                    "ringing": [
                        {"call": c.public(), "join_token": home_token(c.call_id)}
                        for c in manager.ringing()
                        if not group_id or call_group(c.caller) == group_id
                    ],
                }
            )
            await _serve(websocket, member, _ignore)
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            rooms.unregister_device(device_id, member)
            hub.publish({"type": "devices", "online": rooms.devices_online})


async def _ignore(_text: str) -> None:
    return None


async def _serve(websocket: WebSocket, member: Member, on_text: Any) -> None:
    """Forward queued messages to the socket and hand inbound text to ``on_text``."""

    receiver = asyncio.ensure_future(websocket.receive())
    getter = asyncio.ensure_future(member.queue.get())
    try:
        while True:
            done, _ = await asyncio.wait({receiver, getter}, return_when=asyncio.FIRST_COMPLETED)
            if receiver in done:
                incoming = receiver.result()
                if incoming.get("type") == "websocket.disconnect":
                    return
                if incoming.get("text") is not None:
                    await on_text(incoming["text"])
                receiver = asyncio.ensure_future(websocket.receive())
            if getter in done:
                message = getter.result()
                await websocket.send_json(message)
                if message.get("type") == "replaced":
                    return
                getter = asyncio.ensure_future(member.queue.get())
    finally:
        receiver.cancel()
        getter.cancel()
