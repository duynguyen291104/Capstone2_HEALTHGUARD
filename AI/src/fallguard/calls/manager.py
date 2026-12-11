"""Call lifecycle: ringing -> active -> ended, with timeouts and an audit trail."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from fallguard.calls.tokens import TokenSigner
from fallguard.config import CallsConfig

LOGGER = logging.getLogger(__name__)

RINGING, ACTIVE = "RINGING", "ACTIVE"
ENDED, DECLINED, MISSED, CANCELLED, FAILED = "ENDED", "DECLINED", "MISSED", "CANCELLED", "FAILED"
OPEN_STATES = frozenset({RINGING, ACTIVE})
ROLES = ("caregiver", "home")

Listener = Callable[[str, dict[str, Any]], None]


class CallError(RuntimeError):
    """Base class for call lifecycle errors."""


class CallBusy(CallError):
    """Another call is already ringing or active."""


class InvalidTransition(CallError):
    """The requested change is not allowed from the call's current state."""


class UnknownCall(CallError):
    pass


@dataclass(slots=True)
class Call:
    call_id: str
    event_id: str
    caller: str | None
    created_at: float
    status: str = RINGING
    answered_at: float | None = None
    ended_at: float | None = None
    end_reason: str | None = None
    media_connected: bool = False
    ring_deadline_at: float | None = None
    orphaned_at: float | None = None  # nobody is connected to the signalling room

    @property
    def open(self) -> bool:
        return self.status in OPEN_STATES

    @property
    def duration_seconds(self) -> float | None:
        if self.answered_at is None:
            return None
        end = self.ended_at if self.ended_at is not None else self.answered_at
        return round(max(0.0, end - self.answered_at), 1)

    def public(self) -> dict[str, Any]:
        return {
            "call_id": self.call_id,
            "event_id": self.event_id,
            "caller": self.caller,
            "status": self.status,
            "created_at": _iso(self.created_at),
            "ring_deadline_at": _iso(self.ring_deadline_at),
            "answered_at": _iso(self.answered_at),
            "ended_at": _iso(self.ended_at),
            "duration_seconds": self.duration_seconds,
            "end_reason": self.end_reason,
            "media_connected": self.media_connected,
        }


def _iso(timestamp: float | None) -> str | None:
    return datetime.fromtimestamp(timestamp, UTC).isoformat() if timestamp is not None else None


class CallManager:
    """Thread-safe call state machine. All I/O (sockets, Telegram) lives elsewhere."""

    PRUNE_AFTER_SECONDS = 3600.0

    def __init__(
        self,
        config: CallsConfig,
        signer: TokenSigner,
        *,
        store: Any | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.config = config
        self.signer = signer
        self.store = store
        self._clock = clock
        self._lock = threading.RLock()
        self._calls: dict[str, Call] = {}
        self._listeners: list[Listener] = []

    # -- wiring ---------------------------------------------------------------------
    def add_listener(self, listener: Listener) -> None:
        self._listeners.append(listener)

    def _emit(self, kind: str, call: Call) -> None:
        if self.store is not None:
            try:
                self.store.upsert_call({**call.public(), "media_connected": call.media_connected})
            except Exception:  # pragma: no cover - history must never break a call
                LOGGER.exception("Could not persist call %s", call.call_id)
        for listener in self._listeners:
            try:
                listener(kind, call.public())
            except Exception:  # pragma: no cover
                LOGGER.exception("Call listener failed")

    # -- tokens ---------------------------------------------------------------------
    def join_token(self, call_id: str, role: str) -> str:
        return self.signer.sign(
            "join", call_id, role=role, ttl=self.config.token_ttl_seconds
        )

    def start_token(self, event_id: str) -> str:
        return self.signer.sign(
            "start", event_id, role="caregiver", ttl=self.config.start_token_ttl_seconds
        )

    # -- lifecycle ------------------------------------------------------------------
    def create(self, event_id: str, *, caller: str | None = "caregiver") -> tuple[Call, bool]:
        """Start ringing for an event. Returns ``(call, reused)``.

        Asking again for the same event while its call is still open returns that
        call, so a double tap or a second caregiver does not ring the room twice.
        """

        with self._lock:
            for call in self._calls.values():
                if call.open:
                    if call.event_id == event_id:
                        return call, True
                    raise CallBusy("Another call is already in progress")
            now = self._clock()
            call = Call(uuid4().hex, event_id, caller, now,
                        ring_deadline_at=now + self.config.ring_timeout_seconds)
            self._calls[call.call_id] = call
        self._emit("created", call)
        return call, False

    def accept(self, call_id: str) -> Call:
        self.expire()  # A late answer must not win between the deadline and the expiry tick.
        with self._lock:
            call = self._require(call_id)
            if call.status != RINGING:
                raise InvalidTransition(f"Cannot accept a call that is {call.status}")
            call.status, call.answered_at = ACTIVE, self._clock()
        self._emit("accepted", call)
        return call

    def decline(self, call_id: str) -> Call:
        return self._finish(call_id, DECLINED, "declined", only_from=(RINGING,))

    def cancel(self, call_id: str) -> Call:
        return self._finish(call_id, CANCELLED, "cancelled", only_from=(RINGING,))

    def hangup(self, call_id: str, by: str) -> Call:
        """End a call. Hanging up while it still rings declines or cancels it."""

        with self._lock:
            call = self._require(call_id)
            ringing = call.status == RINGING
        if ringing:
            return self.cancel(call_id) if by == "caregiver" else self.decline(call_id)
        return self._finish(call_id, ENDED, f"hangup:{by}", only_from=(ACTIVE,))

    def fail(self, call_id: str, reason: str) -> Call:
        return self._finish(call_id, FAILED, reason, only_from=(ACTIVE,))

    def orphan(self, call_id: str) -> None:
        """Nobody is connected to this call's signalling room; start the reconnect grace."""

        with self._lock:
            call = self._calls.get(call_id)
            if call is not None and call.status == ACTIVE and call.orphaned_at is None:
                call.orphaned_at = self._clock()

    def adopt(self, call_id: str) -> None:
        """Somebody (re)joined the room: cancel the grace countdown."""

        with self._lock:
            call = self._calls.get(call_id)
            if call is not None:
                call.orphaned_at = None

    def mark_media_connected(self, call_id: str) -> Call | None:
        with self._lock:
            call = self._calls.get(call_id)
            if call is None or call.status != ACTIVE or call.media_connected:
                return None
            call.media_connected = True
        self._emit("media", call)
        return call

    def expire(self, now: float | None = None) -> list[Call]:
        """Mark unanswered calls missed and over-long calls ended."""

        current = self._clock() if now is None else now
        changed: list[Call] = []
        with self._lock:
            due = [
                (call, MISSED if call.status == RINGING else ENDED,
                 "ring_timeout" if call.status == RINGING else "max_duration")
                for call in self._calls.values()
                if (call.status == RINGING
                    and current - call.created_at >= self.config.ring_timeout_seconds)
                or (call.status == ACTIVE
                    and call.answered_at is not None
                    and current - call.answered_at >= self.config.max_call_seconds)
            ]
            due += [
                (call, FAILED, "disconnected")
                for call in self._calls.values()
                if call.status == ACTIVE
                and call.orphaned_at is not None
                and current - call.orphaned_at >= self.config.reconnect_grace_seconds
                and all(call is not d[0] for d in due)
            ]
            for call, status, reason in due:
                call.status, call.end_reason, call.ended_at = status, reason, current
                changed.append(call)
        for call in changed:
            self._emit("expired", call)
        self._prune(current)
        return changed

    def recover_stale(self) -> int:
        """Mark calls a previous server process left open as failed (call once at startup)."""

        if self.store is None:
            return 0
        return int(
            self.store.close_stale_calls(
                reason="server_restart", now_iso=_iso(self._clock()) or ""
            )
        )

    def _prune(self, now: float) -> None:
        """Forget long-finished calls in memory; the audit trail stays in the database."""

        with self._lock:
            stale = [
                key
                for key, call in self._calls.items()
                if not call.open
                and call.ended_at is not None
                and now - call.ended_at > self.PRUNE_AFTER_SECONDS
            ]
            for key in stale:
                del self._calls[key]

    # -- queries --------------------------------------------------------------------
    def get(self, call_id: str) -> Call | None:
        with self._lock:
            return self._calls.get(call_id)

    def open_call(self) -> Call | None:
        with self._lock:
            return next((call for call in self._calls.values() if call.open), None)

    def ringing(self) -> list[Call]:
        with self._lock:
            return [call for call in self._calls.values() if call.status == RINGING]

    def history(self, limit: int | None = None, *, group_id: str | None = None) -> list[dict[str, Any]]:
        limit = limit or self.config.history_limit
        if self.store is not None:
            if group_id is not None:
                return self.store.list_calls(limit=limit, group_id=group_id)
            return self.store.list_calls(limit=limit)
        with self._lock:
            calls = sorted((c for c in self._calls.values()
                            if group_id is None or (c.caller or "").startswith(group_id + ":")),
                           key=lambda c: c.created_at, reverse=True)
        return [call.public() for call in calls[:limit]]

    # -- internals ------------------------------------------------------------------
    def _require(self, call_id: str) -> Call:
        call = self._calls.get(call_id)
        if call is None:
            raise UnknownCall(call_id)
        return call

    def _finish(
        self,
        call_id: str,
        status: str,
        reason: str,
        *,
        only_from: tuple[str, ...],
    ) -> Call:
        with self._lock:
            call = self._require(call_id)
            if call.status not in only_from:
                raise InvalidTransition(f"Cannot move a {call.status} call to {status}")
            call.status, call.end_reason, call.ended_at = status, reason, self._clock()
        self._emit("ended", call)
        return call
