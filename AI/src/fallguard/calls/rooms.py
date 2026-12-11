"""WebSocket rooms: relay WebRTC signalling and push call state to participants."""

from __future__ import annotations

import asyncio
import contextlib
import threading
from typing import Any

MAX_SIGNAL_BYTES = 64 * 1024
RELAYED = frozenset({"offer", "answer", "ice", "ready"})


class Member:
    """One connected socket with a thread-safe outbox."""

    def __init__(self, loop: asyncio.AbstractEventLoop, maxsize: int = 100) -> None:
        self.loop = loop
        self.queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=maxsize)

    def push(self, message: dict[str, Any]) -> None:
        """Queue a message from any thread; a slow consumer loses its oldest message."""

        def offer() -> None:
            if self.queue.full():
                with contextlib.suppress(asyncio.QueueEmpty):
                    self.queue.get_nowait()
            self.queue.put_nowait(message)

        with contextlib.suppress(RuntimeError):  # loop already closed while shutting down
            self.loop.call_soon_threadsafe(offer)


class CallRooms:
    """Two roles per call (``caregiver`` and ``home``); the other side is the peer."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rooms: dict[str, dict[str, Member]] = {}
        self._devices: dict[str, Member] = {}
        self._device_groups: dict[str, str | None] = {}

    # -- call rooms -----------------------------------------------------------------
    def join(self, call_id: str, role: str, member: Member) -> Member | None:
        """Add ``member``; returns a previous socket of the same role that was replaced."""

        with self._lock:
            room = self._rooms.setdefault(call_id, {})
            previous = room.get(role)
            room[role] = member
        return previous

    def leave(self, call_id: str, role: str, member: Member) -> tuple[bool, bool]:
        """Remove ``member`` if it is still the current one.

        Returns ``(removed, room_empty)``. A socket that was already replaced by a newer
        one of the same role reports ``removed=False`` so no false "peer left" is sent.
        """

        with self._lock:
            room = self._rooms.get(call_id, {})
            removed = room.get(role) is member
            if removed:
                del room[role]
            empty = not room
            if empty:
                self._rooms.pop(call_id, None)
            return removed, empty

    def peers(self, call_id: str) -> list[str]:
        with self._lock:
            return sorted(self._rooms.get(call_id, {}))

    def send_to_peer(self, call_id: str, from_role: str, message: dict[str, Any]) -> bool:
        with self._lock:
            room = self._rooms.get(call_id, {})
            targets = [m for role, m in room.items() if role != from_role]
        for target in targets:
            target.push(message)
        return bool(targets)

    def broadcast(self, call_id: str, message: dict[str, Any]) -> None:
        with self._lock:
            targets = list(self._rooms.get(call_id, {}).values())
        for target in targets:
            target.push(message)

    # -- home devices ---------------------------------------------------------------
    def register_device(self, device_id: str, member: Member, group_id: str | None = None) -> None:
        with self._lock:
            self._devices[device_id] = member
            self._device_groups[device_id] = group_id

    def unregister_device(self, device_id: str, member: Member) -> None:
        with self._lock:
            if self._devices.get(device_id) is member:
                del self._devices[device_id]
                self._device_groups.pop(device_id, None)

    @property
    def devices_online(self) -> int:
        with self._lock:
            return len(self._devices)

    def devices_online_for(self, group_id: str | None) -> int:
        with self._lock:
            return sum(group_id is None or self._device_groups.get(key) == group_id for key in self._devices)

    def push_to_devices(self, message: dict[str, Any], group_id: str | None = None) -> int:
        with self._lock:
            targets = [member for key, member in self._devices.items()
                       if group_id is None or self._device_groups.get(key) == group_id]
        for target in targets:
            target.push(message)
        return len(targets)
