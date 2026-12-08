"""Notification adapters used by FallGuard."""

from fallguard.notifications.alerts import AlertService, PeriodicRunner, TelegramCallbackPoller
from fallguard.notifications.escalation import EscalationAction, EscalationManager
from fallguard.notifications.telegram import (
    TelegramChatInfo,
    TelegramDeliveryResult,
    TelegramNotificationResult,
    TelegramNotifier,
    alert_keyboard,
    format_escalation_message,
    format_fall_alert,
    format_resolution_message,
    parse_callback_data,
)

__all__ = [
    "AlertService",
    "EscalationAction",
    "EscalationManager",
    "PeriodicRunner",
    "TelegramCallbackPoller",
    "TelegramChatInfo",
    "TelegramDeliveryResult",
    "TelegramNotificationResult",
    "TelegramNotifier",
    "alert_keyboard",
    "format_escalation_message",
    "format_fall_alert",
    "format_resolution_message",
    "parse_callback_data",
]
