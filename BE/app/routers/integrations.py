import httpx
import secrets
import re
from typing import Annotated, Any

from fastapi import APIRouter, Header
from sqlalchemy import select

from app.config import get_settings
from app.dependencies import DbSession
from app.errors import AppError
from app.models import User
from app.schemas import MessageOut
from app.services.telegram_link import LINK_ACTIONS, confirm_link, start_link
from app.services.telegram import telegram_client


router = APIRouter(prefix="/integrations/telegram", tags=["telegram"])


@router.post("/webhook", response_model=MessageOut, include_in_schema=False)
async def telegram_webhook(
    update: dict[str, Any],
    db: DbSession,
    secret_header: Annotated[
        str | None, Header(alias="X-Telegram-Bot-Api-Secret-Token")
    ] = None,
) -> MessageOut:
    configured_secret = get_settings().telegram_webhook_secret
    if not configured_secret or not secret_header or not secrets.compare_digest(
        configured_secret.encode("utf-8"), secret_header.encode("utf-8")
    ):
        raise AppError(401, "INVALID_TELEGRAM_SECRET", "Webhook không hợp lệ")
    return await process_telegram_update(update, db)


async def process_telegram_update(update: dict[str, Any], db: DbSession) -> MessageOut:
    """Handle an update authenticated by the webhook or the Bot API poller."""

    callback = update.get("callback_query")
    if isinstance(callback, dict):
        data = callback.get("data")
        if isinstance(data, str) and data.startswith(LINK_ACTIONS):
            message, sender = callback.get("message"), callback.get("from")
            chat = message.get("chat") if isinstance(message, dict) else None
            if not (isinstance(chat, dict) and isinstance(sender, dict)
                    and chat.get("type") == "private" and type(chat.get("id")) is int
                    and chat["id"] > 0 and sender.get("id") == chat["id"]):
                return MessageOut(message="ignored")
            return MessageOut(message=await confirm_link(db, data, chat["id"], str(callback.get("id", ""))))
        return await process_fallguard_callback(callback, update)

    message = update.get("message")
    if not isinstance(message, dict):
        return MessageOut(message="ignored")
    text, chat, sender = message.get("text"), message.get("chat"), message.get("from")
    if not isinstance(text, str) or not isinstance(chat, dict) or not isinstance(sender, dict):
        return MessageOut(message="ignored")
    chat_id = chat.get("id")
    # Health notifications contain private medical details. Linking a family
    # group/supergroup/channel would expose them to everyone in that chat.
    if (
        chat.get("type") != "private"
        or not isinstance(chat_id, int) or isinstance(chat_id, bool) or chat_id <= 0
        or sender.get("id") != chat_id
    ):
        return MessageOut(message="ignored")
    if text.strip() == "/start":
        linked_user = await db.scalar(select(User).where(
            User.telegram_chat_id == str(chat_id), User.is_active.is_(True),
        ))
        if linked_user:
            reply = "Tài khoản Telegram này đã được liên kết với HealthGuard. Bạn có thể kiểm tra trạng thái trong mục Kết nối thông báo trên web."
        else:
            reply = (
                "Để liên kết tài khoản, hãy đăng nhập HealthGuard, vào Kết nối thông báo "
                "và chọn Tạo liên kết Telegram → Mở Telegram → Start. "
                "Nếu mở liên kết không được, sao chép nguyên lệnh /start kèm mã đang hiển thị trên web rồi gửi vào đây. "
                "Chỉ gửi /start sẽ không tạo liên kết."
            )
        await telegram_client.send_message(chat_id=str(chat_id), text=reply)
        return MessageOut(message="already linked" if linked_user else "link code required")
    if not text.startswith("/start "):
        return MessageOut(message="ignored")
    parts = text.split(maxsplit=1)
    if len(parts) != 2:
        return MessageOut(message="invalid code")
    raw_code = parts[1].strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{16,200}", raw_code):
        return MessageOut(message="invalid code")
    return MessageOut(message=await start_link(db, raw_code, chat_id))


async def process_fallguard_callback(callback: dict, update: dict) -> MessageOut:
    message, sender = callback.get("message"), callback.get("from")
    chat = message.get("chat") if isinstance(message, dict) else None
    data = callback.get("data")
    if not (isinstance(chat, dict) and isinstance(sender, dict) and chat.get("type") == "private"
            and isinstance(chat.get("id"), int) and chat["id"] > 0 and sender.get("id") == chat["id"]
            and isinstance(data, str) and data.startswith(("ack:", "false:"))):
        return MessageOut(message="ignored")
    settings = get_settings()
    handled = False
    if settings.fallguard_service_key:
        try:
            async with httpx.AsyncClient(timeout=15, trust_env=False) as client:
                response = await client.post(
                    f"{settings.fallguard_base_url.rstrip('/')}/v1/integrations/telegram/update",
                    headers={"X-HealthGuard-Service-Key": settings.fallguard_service_key}, json=update,
                )
            response.raise_for_status()
            handled = response.json().get("handled") is True
        except (httpx.HTTPError, ValueError):
            # Do not acknowledge the provider update; it must be retried after AI recovers.
            raise AppError(503, "AI_CALLBACK_UNAVAILABLE", "AI chưa sẵn sàng xử lý phản hồi Telegram.") from None
    await telegram_client.answer_callback(str(callback.get("id", "")), "Đã ghi nhận." if handled else "Không có quyền hoặc sự kiện không còn chờ xử lý.")
    return MessageOut(message="handled" if handled else "ignored")
