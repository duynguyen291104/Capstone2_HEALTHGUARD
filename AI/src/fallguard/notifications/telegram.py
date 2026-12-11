from __future__ import annotations

import contextlib
import json
import logging
import math
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx

LOGGER = logging.getLogger(__name__)

_TRUE_VALUES = frozenset({"1", "true", "yes", "on", "enabled"})
_FALSE_VALUES = frozenset({"0", "false", "no", "off", "disabled"})
_TOKEN_IN_URL = re.compile(r"(?<=/bot)[^/\s]+", flags=re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class TelegramDeliveryResult:
    """Outcome for one Telegram recipient."""

    chat_id: str
    method: str
    success: bool
    status_code: int | None = None
    message_id: int | None = None
    error: str | None = None


@dataclass(frozen=True, slots=True)
class TelegramNotificationResult:
    """Aggregate outcome for a Telegram notification."""

    enabled: bool
    deliveries: tuple[TelegramDeliveryResult, ...] = ()
    skipped_reason: str | None = None

    @property
    def success(self) -> bool:
        return bool(self.deliveries) and all(item.success for item in self.deliveries)

    @property
    def sent_count(self) -> int:
        return sum(item.success for item in self.deliveries)

    @property
    def failed_count(self) -> int:
        return sum(not item.success for item in self.deliveries)

    def __bool__(self) -> bool:
        return self.success


@dataclass(frozen=True, slots=True)
class TelegramChatInfo:
    """A recent chat discovered from Telegram updates."""

    chat_id: str
    chat_type: str
    title: str
    username: str | None = None


class TelegramNotifier:
    """Best-effort Telegram Bot API notifier.

    Bot credentials are intentionally private and excluded from ``repr`` and
    delivery errors. Network failures are returned as structured results so a
    notification can never terminate the inference pipeline.
    """

    def __init__(
        self,
        bot_token: str | None,
        chat_ids: str | Sequence[str] | None,
        *,
        enabled: bool | None = None,
        timeout_seconds: float = 8.0,
        api_base_url: str = "https://api.telegram.org",
        escalation_chat_ids: str | Sequence[str] | None = None,
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be greater than zero")

        self._bot_token = bot_token.strip() if bot_token else ""
        self.chat_ids = _normalise_chat_ids(chat_ids)
        self.escalation_chat_ids = _normalise_chat_ids(escalation_chat_ids)
        self.timeout_seconds = float(timeout_seconds)
        self.api_base_url = api_base_url.rstrip("/")
        self._requested_enabled = (
            bool(self._bot_token and self.chat_ids) if enabled is None else bool(enabled)
        )

    def __repr__(self) -> str:
        return (
            f"{type(self).__name__}(enabled={self.enabled!r}, "
            f"chat_ids={self.chat_ids!r}, timeout_seconds={self.timeout_seconds!r})"
        )

    @classmethod
    def from_env(
        cls,
        environ: Mapping[str, str] | None = None,
        *,
        timeout_seconds: float | None = None,
    ) -> TelegramNotifier:
        """Create a notifier from FallGuard environment variables.

        ``FALLGUARD_TELEGRAM_CHAT_IDS`` accepts comma, semicolon, or whitespace
        separated IDs. ``FALLGUARD_TELEGRAM_CHAT_ID`` remains available for a
        single recipient.
        """

        if environ is None:
            _load_local_dotenv()
        values = os.environ if environ is None else environ
        token = values.get("FALLGUARD_TELEGRAM_BOT_TOKEN")
        chat_ids = values.get("FALLGUARD_TELEGRAM_CHAT_IDS") or values.get(
            "FALLGUARD_TELEGRAM_CHAT_ID"
        )
        enabled_value = values.get("FALLGUARD_TELEGRAM_ENABLED")
        enabled = _parse_optional_bool(enabled_value)
        configured_timeout = timeout_seconds
        if configured_timeout is None:
            raw_timeout = values.get("FALLGUARD_TELEGRAM_TIMEOUT_SECONDS", "8")
            try:
                configured_timeout = float(raw_timeout)
            except ValueError:
                configured_timeout = 8.0
        if not math.isfinite(configured_timeout) or configured_timeout <= 0:
            configured_timeout = 8.0
        return cls(
            token,
            chat_ids,
            enabled=enabled,
            timeout_seconds=configured_timeout,
            escalation_chat_ids=values.get("FALLGUARD_TELEGRAM_ESCALATION_CHAT_IDS"),
        )

    @property
    def enabled(self) -> bool:
        return bool(self._requested_enabled and self._bot_token and self.chat_ids)

    @property
    def all_chat_ids(self) -> tuple[str, ...]:
        """Primary recipients followed by escalation contacts, without duplicates."""

        return tuple(dict.fromkeys((*self.chat_ids, *self.escalation_chat_ids)))

    def recipients(self, target: str) -> tuple[str, ...]:
        """Resolve an escalation target; an empty secondary list falls back to primary."""

        if target == "all":
            return self.all_chat_ids
        if target == "secondary":
            return self.escalation_chat_ids or self.chat_ids
        return self.chat_ids

    def notify(
        self,
        event: Mapping[str, Any],
        *,
        snapshot_jpeg: bytes | bytearray | memoryview | Path | None = None,
        reply_markup: Mapping[str, Any] | None = None,
    ) -> TelegramNotificationResult:
        """Send a Vietnamese fall alert built from an event mapping."""

        caption = format_fall_alert(event)
        if snapshot_jpeg is None:
            return self.send_text(caption, reply_markup=reply_markup)
        try:
            jpeg_bytes = _read_jpeg(snapshot_jpeg)
        except (OSError, TypeError, ValueError) as error:
            LOGGER.warning(
                "Cannot read the local fall snapshot; sending a text-only Telegram alert: %s",
                _sanitise_error(error, self._bot_token),
            )
            return self.send_text(caption, reply_markup=reply_markup)
        return self.send_photo(jpeg_bytes, caption=caption, reply_markup=reply_markup)

    def send_text(
        self,
        text: str,
        *,
        chat_ids: Sequence[str] | None = None,
        reply_markup: Mapping[str, Any] | None = None,
    ) -> TelegramNotificationResult:
        if not self.enabled:
            return self._disabled_result()

        message = str(text).strip()[:4096]
        extra = _markup_field(reply_markup)
        deliveries = tuple(
            self._deliver(
                chat_id,
                "sendMessage",
                data={"chat_id": chat_id, "text": message, **extra},
            )
            for chat_id in (self.chat_ids if chat_ids is None else chat_ids)
        )
        return TelegramNotificationResult(enabled=True, deliveries=deliveries)

    def get_updates(
        self, offset: int | None = None, *, include_messages: bool = False
    ) -> list[Mapping[str, Any]]:
        """Fetch pending button presses (short poll); ``offset`` acknowledges older ones."""

        if not self._bot_token:
            return []
        params: dict[str, Any] = {
            "timeout": 0,
            "allowed_updates": json.dumps(
                ["message", "callback_query"] if include_messages else ["callback_query"]
            ),
        }
        if offset is not None:
            params["offset"] = offset
        try:
            response = httpx.get(
                f"{self.api_base_url}/bot{self._bot_token}/getUpdates",
                params=params,
                timeout=self.timeout_seconds,
                headers={"User-Agent": "FallGuard-AI/0.1"},
            )
            body = _response_json(response)
        except (httpx.HTTPError, OSError) as error:
            LOGGER.warning(
                "Telegram getUpdates failed: %s", _sanitise_error(error, self._bot_token)
            )
            return []
        result = body.get("result")
        if not response.is_success or not isinstance(result, list):
            return []
        return [item for item in result if isinstance(item, Mapping)]

    def answer_callback_query(self, callback_query_id: str, text: str) -> bool:
        if not self._bot_token or not callback_query_id:
            return False
        try:
            response = httpx.post(
                f"{self.api_base_url}/bot{self._bot_token}/answerCallbackQuery",
                data={"callback_query_id": callback_query_id, "text": text[:200]},
                timeout=self.timeout_seconds,
                headers={"User-Agent": "FallGuard-AI/0.1"},
            )
            return bool(response.is_success)
        except (httpx.HTTPError, OSError):
            return False

    def send_photo(
        self,
        snapshot_jpeg: bytes | bytearray | memoryview | Path,
        *,
        caption: str,
        filename: str = "fallguard-event.jpg",
        reply_markup: Mapping[str, Any] | None = None,
    ) -> TelegramNotificationResult:
        if not self.enabled:
            return self._disabled_result()

        try:
            jpeg_bytes = _read_jpeg(snapshot_jpeg)
        except (OSError, TypeError, ValueError) as error:
            public_error = _sanitise_error(error, self._bot_token)
            deliveries = tuple(
                TelegramDeliveryResult(
                    chat_id=chat_id,
                    method="sendPhoto",
                    success=False,
                    error=public_error,
                )
                for chat_id in self.chat_ids
            )
            return TelegramNotificationResult(enabled=True, deliveries=deliveries)

        deliveries = tuple(
            self._deliver(
                chat_id,
                "sendPhoto",
                data={
                    "chat_id": chat_id,
                    "caption": str(caption).strip()[:1024],
                    **_markup_field(reply_markup),
                },
                files={"photo": (filename, jpeg_bytes, "image/jpeg")},
            )
            for chat_id in self.chat_ids
        )
        return TelegramNotificationResult(enabled=True, deliveries=deliveries)

    def discover_recent_chats(self) -> tuple[TelegramChatInfo, ...]:
        """Return unique chats that recently sent an update to this bot."""

        if not self._bot_token:
            raise ValueError(
                "Thiếu FALLGUARD_TELEGRAM_BOT_TOKEN; không thể tìm Chat ID."
            )
        endpoint = f"{self.api_base_url}/bot{self._bot_token}/getUpdates"
        try:
            response = httpx.get(
                endpoint,
                timeout=self.timeout_seconds,
                headers={"User-Agent": "FallGuard-AI/0.1"},
            )
            body = _response_json(response)
        except httpx.TimeoutException as error:
            raise RuntimeError(
                "Hết thời gian chờ khi lấy Telegram updates."
            ) from error
        except (httpx.HTTPError, OSError) as error:
            raise RuntimeError(
                "Không thể kết nối Telegram Bot API để tìm Chat ID."
            ) from error

        if not response.is_success or not body.get("ok", False):
            description = _sanitise_text(
                str(body.get("description") or f"HTTP {response.status_code}"),
                self._bot_token,
            )
            raise RuntimeError(f"Telegram không trả về updates: {description}")

        updates = body.get("result")
        if not isinstance(updates, Sequence) or isinstance(
            updates, (str, bytes, bytearray)
        ):
            return ()
        chats: dict[str, TelegramChatInfo] = {}
        for update in updates:
            if not isinstance(update, Mapping):
                continue
            chat = _chat_from_update(update)
            if chat is not None:
                chats[chat.chat_id] = chat
        return tuple(chats.values())

    def _disabled_result(self) -> TelegramNotificationResult:
        return TelegramNotificationResult(
            enabled=False,
            skipped_reason="Telegram chưa được bật hoặc chưa đủ cấu hình.",
        )

    def _deliver(
        self,
        chat_id: str,
        method: str,
        *,
        data: Mapping[str, str],
        files: Mapping[str, tuple[str, bytes, str]] | None = None,
    ) -> TelegramDeliveryResult:
        endpoint = f"{self.api_base_url}/bot{self._bot_token}/{method}"
        try:
            response = httpx.post(
                endpoint,
                data=dict(data),
                files=dict(files) if files else None,
                timeout=self.timeout_seconds,
                headers={"User-Agent": "FallGuard-AI/0.1"},
            )
            body = _response_json(response)
            if response.is_success and body.get("ok", True):
                result = body.get("result")
                message_id = result.get("message_id") if isinstance(result, Mapping) else None
                return TelegramDeliveryResult(
                    chat_id=chat_id,
                    method=method,
                    success=True,
                    status_code=response.status_code,
                    message_id=message_id if isinstance(message_id, int) else None,
                )

            description = body.get("description")
            error = (
                str(description)
                if description
                else f"Telegram trả về HTTP {response.status_code}."
            )
            error = _sanitise_text(error, self._bot_token)
            LOGGER.warning(
                "Telegram delivery failed for chat %s: HTTP %s",
                chat_id,
                response.status_code,
            )
            return TelegramDeliveryResult(
                chat_id=chat_id,
                method=method,
                success=False,
                status_code=response.status_code,
                error=error,
            )
        except httpx.TimeoutException:
            error = "Hết thời gian chờ phản hồi từ Telegram."
        except (httpx.HTTPError, OSError) as exception:
            error = _sanitise_error(exception, self._bot_token)

        LOGGER.warning("Telegram delivery failed for chat %s: %s", chat_id, error)
        return TelegramDeliveryResult(
            chat_id=chat_id,
            method=method,
            success=False,
            error=error,
        )


def format_fall_alert(event: Mapping[str, Any]) -> str:
    """Build a compact Vietnamese alert from a FallGuard event mapping."""

    metadata = event.get("metadata")
    details = metadata if isinstance(metadata, Mapping) else {}

    event_id = _event_value(event, details, "event_id", default="Không có")
    camera_id = _event_value(event, details, "camera_id", default="Không xác định")
    person_id = _event_value(event, details, "person_id", default="Không xác định")
    risk = _event_value(event, details, "risk_level", "risk", default="HIGH")
    posture = _event_value(event, details, "posture", "activity", default="LYING")
    probability = _event_value(
        event,
        details,
        "fall_probability",
        "smoothed_fall_probability",
    )
    inactive = _event_value(event, details, "inactive_seconds")
    risk_score = _event_value(event, details, "risk_score")
    explanation = details.get("explanation") or event.get("explanation")

    lines = [
        "🚨 FALLGUARD – PHÁT HIỆN TÉ NGÃ",
        "",
        f"Thời gian: {_format_event_time(event)}",
        f"Camera: {_safe_field(camera_id)}",
        f"Người: {_safe_field(person_id)}",
        f"Mức nguy cơ: {_safe_field(risk)}",
    ]
    probability_text = _format_probability(probability)
    if probability_text is not None:
        lines.append(f"Xác suất té ngã: {probability_text}")
    lines.append(f"Tư thế: {_safe_field(posture)}")
    inactive_text = _format_seconds(inactive)
    if inactive_text is not None:
        lines.append(f"Thời gian bất động: {inactive_text}")
    with contextlib.suppress(TypeError, ValueError):
        lines.append(f"Điểm rủi ro: {float(risk_score):.0f}/100")
    if isinstance(explanation, Sequence) and not isinstance(explanation, (str, bytes)):
        reasons = [_safe_field(item) for item in explanation[1:5] if str(item).strip()]
        if reasons:
            lines.append("Lý do:")
            lines.extend(f"• {reason}" for reason in reasons)
    lines.extend(
        [
            f"Mã sự kiện: {_safe_field(event_id)}",
            "",
            "Vui lòng kiểm tra người được giám sát ngay!",
        ]
    )
    return "\n".join(lines)


def alert_keyboard(
    event_id: str,
    call_url: str | None = None,
    *,
    with_ack: bool = True,
) -> dict[str, Any]:
    """Inline buttons: stop escalation, and optionally open a one-tap video call.

    A Telegram bot cannot place a video call itself, so the call button is a URL
    button that opens the FallGuard call page (it must be a public https URL).
    """

    rows: list[list[dict[str, str]]] = []
    if call_url:
        rows.append([{"text": "📹 Gọi video", "url": call_url}])
    if with_ack:
        rows.append(
            [
                {"text": "✅ Đã kiểm tra", "callback_data": f"ack:{event_id}"},
                {"text": "❌ Cảnh báo giả", "callback_data": f"false:{event_id}"},
            ]
        )
    return {"inline_keyboard": rows}


def parse_callback_data(data: str) -> tuple[str, str] | None:
    """Split ``ack:<id>`` / ``false:<id>`` into (resolution, event_id)."""

    action, separator, event_id = str(data).partition(":")
    if not separator or not event_id.strip():
        return None
    resolution = {"ack": "acknowledged", "false": "false_alarm"}.get(action)
    return (resolution, event_id.strip()) if resolution else None


def format_escalation_message(
    event: Mapping[str, Any],
    *,
    step: int,
    elapsed_seconds: float,
    target: str,
) -> str:
    """Reminder text for an unacknowledged confirmed fall."""

    metadata = event.get("metadata")
    details = metadata if isinstance(metadata, Mapping) else {}
    event_id = _event_value(event, details, "event_id", default="Không có")
    camera_id = _event_value(event, details, "camera_id", default="Không xác định")
    person_id = _event_value(event, details, "person_id", default="Không xác định")
    minutes, seconds = divmod(int(max(elapsed_seconds, 0)), 60)
    lines = [
        f"⏰ FALLGUARD – NHẮC LẠI LẦN {step}",
        "",
        f"Chưa ai xác nhận sự kiện sau {minutes:02d}:{seconds:02d}.",
        f"Mã sự kiện: {_safe_field(event_id)}",
        f"Camera: {_safe_field(camera_id)}",
        f"Người: {_safe_field(person_id)}",
    ]
    risk_score = _event_value(event, details, "risk_score")
    with contextlib.suppress(TypeError, ValueError):
        lines.append(f"Điểm rủi ro: {float(risk_score):.0f}/100")
    if target != "primary":
        lines.append("Đã mở rộng thông báo tới người liên hệ dự phòng.")
    lines.extend(["", "Hãy kiểm tra người được giám sát và bấm nút bên dưới."])
    return "\n".join(lines)


def format_resolution_message(
    event_id: str,
    resolution: str,
    *,
    by: str | None = None,
) -> str:
    """Notice that stops everyone from acting on an already handled alert."""

    who = f" bởi {_safe_field(by)}" if by else ""
    headline = {
        "acknowledged": "✅ FALLGUARD – SỰ KIỆN ĐÃ ĐƯỢC XÁC NHẬN",
        "false_alarm": "ℹ️ FALLGUARD – ĐÃ ĐÁNH DẤU CẢNH BÁO GIẢ",
        "recovered": "✅ FALLGUARD – NGƯỜI ĐÃ TỰ ĐỨNG DẬY",
    }.get(resolution, "FALLGUARD – SỰ KIỆN ĐÃ ĐƯỢC XỬ LÝ")
    return f"{headline}\n\nMã sự kiện: {_safe_field(event_id)}\nXử lý{who}. Ngừng nhắc lại."


def _markup_field(reply_markup: Mapping[str, Any] | None) -> dict[str, str]:
    if not reply_markup:
        return {}
    return {"reply_markup": json.dumps(reply_markup, ensure_ascii=False)}


def _normalise_chat_ids(chat_ids: str | Sequence[str] | None) -> tuple[str, ...]:
    if chat_ids is None:
        return ()
    raw_items = re.split(r"[,;\s]+", chat_ids) if isinstance(chat_ids, str) else chat_ids
    result: list[str] = []
    for item in raw_items:
        value = str(item).strip()
        if value and value not in result:
            result.append(value)
    return tuple(result)


def _load_local_dotenv() -> None:
    """Load workspace-local secrets without overriding the active shell."""

    dotenv_path = Path.cwd() / ".env"
    if not dotenv_path.is_file():
        return
    try:
        from dotenv import load_dotenv

        load_dotenv(dotenv_path=dotenv_path, override=False)
    except (OSError, UnicodeError, ValueError):
        LOGGER.warning(
            "Could not load local Telegram configuration from .env; "
            "the parser error was hidden to protect secrets."
        )


def _parse_optional_bool(value: str | None) -> bool | None:
    if value is None or not value.strip():
        return None
    normalised = value.strip().lower()
    if normalised in _TRUE_VALUES:
        return True
    if normalised in _FALSE_VALUES:
        return False
    return None


def _read_jpeg(source: bytes | bytearray | memoryview | Path) -> bytes:
    data = source.read_bytes() if isinstance(source, Path) else bytes(source)
    if not data:
        raise ValueError("Ảnh chụp JPEG đang rỗng.")
    return data


def _response_json(response: httpx.Response) -> Mapping[str, Any]:
    try:
        body = response.json()
    except ValueError:
        return {}
    return body if isinstance(body, Mapping) else {}


def _chat_from_update(update: Mapping[str, Any]) -> TelegramChatInfo | None:
    candidate: Any = None
    for key in (
        "message",
        "edited_message",
        "channel_post",
        "edited_channel_post",
        "my_chat_member",
        "chat_member",
        "chat_join_request",
    ):
        value = update.get(key)
        if isinstance(value, Mapping):
            candidate = value.get("chat")
            if isinstance(candidate, Mapping):
                break
    callback = update.get("callback_query")
    if not isinstance(candidate, Mapping) and isinstance(callback, Mapping):
        message = callback.get("message")
        if isinstance(message, Mapping):
            candidate = message.get("chat")
    if not isinstance(candidate, Mapping) or candidate.get("id") is None:
        return None

    first_name = str(candidate.get("first_name") or "").strip()
    last_name = str(candidate.get("last_name") or "").strip()
    title = str(candidate.get("title") or "").strip()
    display_name = title or " ".join(
        part for part in (first_name, last_name) if part
    )
    return TelegramChatInfo(
        chat_id=str(candidate["id"]),
        chat_type=str(candidate.get("type") or "unknown"),
        title=display_name or "Không có tên",
        username=(
            str(candidate["username"]).strip()
            if candidate.get("username")
            else None
        ),
    )


def _sanitise_error(error: BaseException, token: str) -> str:
    if isinstance(error, httpx.HTTPError):
        return "Không thể kết nối đến Telegram Bot API."
    return _sanitise_text(str(error), token) or "Không thể gửi thông báo Telegram."


def _sanitise_text(value: str, token: str) -> str:
    result = value.replace(token, "[REDACTED]") if token else value
    return _TOKEN_IN_URL.sub("[REDACTED]", result)


def _event_value(
    event: Mapping[str, Any],
    metadata: Mapping[str, Any],
    *keys: str,
    default: Any = None,
) -> Any:
    for source in (event, metadata):
        for key in keys:
            value = source.get(key)
            if value is not None and value != "":
                return value
    return default


def _format_event_time(event: Mapping[str, Any]) -> str:
    for key in ("occurred_at", "timestamp_iso", "created_at"):
        value = event.get(key)
        if value:
            return _safe_field(value)

    timestamp = event.get("timestamp_ms")
    try:
        timestamp_ms = float(timestamp)
    except (TypeError, ValueError):
        return datetime.now().astimezone().strftime("%d/%m/%Y %H:%M:%S")
    if timestamp_ms >= 100_000_000_000:
        return datetime.fromtimestamp(timestamp_ms / 1000).astimezone().strftime(
            "%d/%m/%Y %H:%M:%S"
        )
    return f"{timestamp_ms / 1000:.2f} giây (trong video)"


def _format_probability(value: Any) -> str | None:
    try:
        probability = float(value)
    except (TypeError, ValueError):
        return None
    if probability <= 1:
        probability *= 100
    return f"{probability:.1f}%"


def _format_seconds(value: Any) -> str | None:
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return None
    return f"{seconds:.1f} giây"


def _safe_field(value: Any) -> str:
    return str(getattr(value, "value", value)).replace("\r", " ").replace("\n", " ").strip()
