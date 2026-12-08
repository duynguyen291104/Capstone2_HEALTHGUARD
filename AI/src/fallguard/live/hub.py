"""Thread-safe fan-out of live status messages to WebSocket subscribers."""

from __future__ import annotations

import asyncio
import threading
from collections import deque
from typing import Any


class Subscription:
    """One consumer: an asyncio queue fed from any thread."""

    def __init__(self, loop: asyncio.AbstractEventLoop, maxsize: int = 200) -> None:
        self.loop = loop
        self.queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=maxsize)
        self.dropped = 0

    def _offer(self, message: dict[str, Any]) -> None:
        # Runs on the event loop thread. Slow consumers lose their oldest message
        # instead of blocking the inference thread.
        if self.queue.full():
            try:
                self.queue.get_nowait()
                self.dropped += 1
            except asyncio.QueueEmpty:  # pragma: no cover - raced with the consumer
                pass
        self.queue.put_nowait(message)


class EventHub:
    """Keeps the latest status/alerts and pushes new messages to subscribers."""

    def __init__(self, history_points: int = 120, alert_history: int = 20) -> None:
        self._lock = threading.Lock()
        self._subscribers: list[Subscription] = []
        self._history: deque[dict[str, Any]] = deque(maxlen=history_points)
        self._alerts: deque[dict[str, Any]] = deque(maxlen=alert_history)
        self._latest: dict[str, Any] | None = None

    def publish(self, message: dict[str, Any]) -> None:
        kind = message.get("type")
        with self._lock:
            if kind == "status":
                self._latest = message
                if message.get("fresh", True):
                    self._history.append(_history_point(message))
            elif kind in {"alert", "escalation", "resolved"}:
                self._alerts.append(message)
            subscribers = list(self._subscribers)
        for subscriber in subscribers:
            try:
                subscriber.loop.call_soon_threadsafe(subscriber._offer, message)
            except RuntimeError:  # event loop already closed
                self.unsubscribe(subscriber)

    def subscribe(self, loop: asyncio.AbstractEventLoop) -> Subscription:
        subscription = Subscription(loop)
        with self._lock:
            self._subscribers.append(subscription)
        return subscription

    def unsubscribe(self, subscription: Subscription) -> None:
        with self._lock:
            if subscription in self._subscribers:
                self._subscribers.remove(subscription)

    @property
    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subscribers)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "latest": self._latest,
                "history": list(self._history),
                "alerts": list(self._alerts),
            }

    def reset(self) -> None:
        with self._lock:
            self._history.clear()
            self._latest = None


def _history_point(status: dict[str, Any]) -> dict[str, Any]:
    """Compact sample for the dashboard sparkline."""

    return {
        "t": status.get("timestamp_ms"),
        "p": status.get("smoothed_fall_probability"),
        "r": status.get("risk_score"),
        "s": status.get("state"),
    }
