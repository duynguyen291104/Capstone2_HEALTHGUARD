"""Time-based escalation of unacknowledged fall alerts.

The manager is deterministic and I/O free: callers pass (or inject) a clock and
decide how each due :class:`EscalationAction` is delivered. That keeps the policy
unit-testable without sleeping or touching the network.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from fallguard.config import EscalationConfig

PENDING = "pending"


@dataclass(frozen=True, slots=True)
class EscalationAction:
    """A reminder/escalation step that has just become due."""

    event_id: str
    step: int  # 1-based position in the configured step list
    target: str  # primary | secondary | all
    elapsed_seconds: float
    event: Mapping[str, Any]


@dataclass(slots=True)
class EscalationTicket:
    event_id: str
    event: dict[str, Any]
    started_at: float
    fired_steps: int = 0
    audience: set[str] = field(default_factory=lambda: {"primary"})
    resolution: str = PENDING
    resolved_by: str | None = None
    resolved_at: float | None = None

    @property
    def pending(self) -> bool:
        return self.resolution == PENDING


class EscalationManager:
    """Tracks unacknowledged confirmed falls and yields due escalation steps."""

    def __init__(
        self,
        config: EscalationConfig | None = None,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.config = config or EscalationConfig()
        self._clock = clock
        self._lock = threading.RLock()
        self._tickets: dict[str, EscalationTicket] = {}

    @property
    def enabled(self) -> bool:
        return self.config.enabled

    def register(
        self,
        event: Mapping[str, Any],
        *,
        started_at: float | None = None,
        fired_steps: int = 0,
    ) -> bool:
        """Start tracking an alert. Returns False when disabled or already known."""

        event_id = str(event.get("event_id") or "").strip()
        if not self.enabled or not event_id:
            return False
        with self._lock:
            if event_id in self._tickets:
                return False
            self._tickets[event_id] = EscalationTicket(
                event_id=event_id,
                event=dict(event),
                started_at=self._clock() if started_at is None else float(started_at),
                fired_steps=min(max(int(fired_steps), 0), len(self.config.steps)),
            )
        return True

    def acknowledge(
        self,
        event_id: str,
        resolution: str,
        by: str | None = None,
    ) -> EscalationTicket | None:
        """Resolve a pending ticket. The first resolution wins; later ones return None."""

        with self._lock:
            ticket = self._tickets.get(event_id)
            if ticket is None or not ticket.pending:
                return None
            ticket.resolution = resolution
            ticket.resolved_by = by
            ticket.resolved_at = self._clock()
            return ticket

    def due_actions(self, now: float | None = None) -> list[EscalationAction]:
        """Return (and mark as fired) the newest due step of every pending ticket."""

        current = self._clock() if now is None else float(now)
        steps = self.config.steps
        actions: list[EscalationAction] = []
        with self._lock:
            for ticket in self._tickets.values():
                if not ticket.pending or ticket.fired_steps >= len(steps):
                    continue
                elapsed = current - ticket.started_at
                due = ticket.fired_steps
                while due < len(steps) and elapsed >= steps[due].after_seconds:
                    due += 1
                if due == ticket.fired_steps:
                    continue
                ticket.fired_steps = due
                step = steps[due - 1]
                ticket.audience.add(step.target)
                actions.append(
                    EscalationAction(
                        event_id=ticket.event_id,
                        step=due,
                        target=step.target,
                        elapsed_seconds=elapsed,
                        event=ticket.event,
                    )
                )
        return actions

    def get(self, event_id: str) -> EscalationTicket | None:
        with self._lock:
            return self._tickets.get(event_id)

    def active(self, now: float | None = None) -> list[dict[str, Any]]:
        """Pending tickets with the time left until their next step."""

        current = self._clock() if now is None else float(now)
        steps = self.config.steps
        rows: list[dict[str, Any]] = []
        with self._lock:
            for ticket in self._tickets.values():
                if not ticket.pending:
                    continue
                elapsed = max(0.0, current - ticket.started_at)
                next_step = steps[ticket.fired_steps] if ticket.fired_steps < len(steps) else None
                rows.append(
                    {
                        "event_id": ticket.event_id,
                        "camera_id": ticket.event.get("camera_id"),
                        "person_id": ticket.event.get("person_id"),
                        "elapsed_seconds": round(elapsed, 1),
                        "steps_fired": ticket.fired_steps,
                        "steps_total": len(steps),
                        "next_step_in_seconds": (
                            round(max(0.0, next_step.after_seconds - elapsed), 1)
                            if next_step is not None
                            else None
                        ),
                        "next_target": next_step.target if next_step is not None else None,
                    }
                )
        return rows

    def prune(self, *, keep_resolved_seconds: float = 3600.0) -> int:
        """Drop long-resolved tickets so the in-memory table stays small."""

        cutoff = self._clock() - keep_resolved_seconds
        with self._lock:
            stale = [
                key
                for key, ticket in self._tickets.items()
                if not ticket.pending and (ticket.resolved_at or 0.0) < cutoff
            ]
            for key in stale:
                del self._tickets[key]
        return len(stale)
