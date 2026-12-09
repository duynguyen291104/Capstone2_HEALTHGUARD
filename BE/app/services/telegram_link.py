"""Private-chat proof and explicit confirmation when moving a Telegram link."""

import base64
import hashlib
import hmac
import uuid
from datetime import UTC, datetime

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models import TelegramLinkCode, User
from app.security import hash_invitation_token
from app.services.telegram import telegram_client

LINK_ACTIONS = ("tg-link:", "tg-stop:")


def confirmation_data(action: str, code_id: uuid.UUID, chat_id: int) -> str:
    # 63 ASCII bytes, below Telegram's 64-byte callback limit. The callback
    # reveals neither the login-issued raw link code nor a login JWT.
    value = f"{action}{code_id.hex}:{chat_id}"
    digest = hmac.new(get_settings().jwt_secret.encode(), value.encode(), hashlib.sha256).digest()[
        :16
    ]
    signature = base64.urlsafe_b64encode(digest).decode().rstrip("=")
    return f"{action}{code_id.hex}:{signature}"


async def locked_link(db: AsyncSession, code_id: uuid.UUID, chat_id: int):
    owner_id = await db.scalar(
        select(TelegramLinkCode.user_id).where(TelegramLinkCode.id == code_id)
    )
    if not owner_id:
        return None
    # Stable User -> Code lock ordering also matches link issuance. Ordering
    # the users prevents reciprocal transfers from taking opposite locks.
    users = (
        await db.scalars(
            select(User)
            .where(
                or_(
                    User.id == owner_id,
                    User.telegram_chat_id == str(chat_id),
                )
            )
            .order_by(User.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).all()
    code = await db.scalar(
        select(TelegramLinkCode)
        .where(
            TelegramLinkCode.id == code_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    owner = next((user for user in users if user.id == owner_id), None)
    previous = next(
        (user for user in users if user.telegram_chat_id == str(chat_id) and user.id != owner_id),
        None,
    )
    if not owner or not owner.is_active or not code or code.used_at:
        return None
    expires = code.expires_at
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=UTC)
    if expires <= datetime.now(UTC):
        return None
    return code, owner, previous


async def finish_link(db, code, owner, chat_id, previous=None):
    if previous is not None:
        previous.telegram_chat_id = None
        # Free the unique chat before assigning it to its new account.
        await db.flush()
    owner.telegram_chat_id = str(chat_id)
    code.used_at = datetime.now(UTC)
    await db.commit()
    await telegram_client.send_message(
        chat_id=str(chat_id),
        text=(
            f"Đã liên kết Telegram với tài khoản HealthGuard: {owner.full_name}. "
            "Quay lại tài khoản này trên web, kiểm tra trạng thái và chọn Gửi tin kiểm tra."
        ),
    )


async def start_link(db: AsyncSession, raw_code: str, chat_id: int) -> str:
    code_id = await db.scalar(
        select(TelegramLinkCode.id).where(
            TelegramLinkCode.code_hash == hash_invitation_token(raw_code),
        )
    )
    if not code_id:
        await telegram_client.send_message(
            chat_id=str(chat_id), text="Mã liên kết HealthGuard không hợp lệ."
        )
        return "invalid code"
    link = await locked_link(db, code_id, chat_id)
    if not link:
        # Preserve the account-unavailable distinction without calling the
        # provider for disabled users.
        active = await db.scalar(
            select(User.is_active)
            .join(
                TelegramLinkCode,
                TelegramLinkCode.user_id == User.id,
            )
            .where(TelegramLinkCode.id == code_id)
        )
        if active is not True:
            return "account unavailable"
        await telegram_client.send_message(
            chat_id=str(chat_id),
            text="Mã liên kết đã hết hạn hoặc đã được dùng. Tạo mã mới trên web.",
        )
        return "expired code"
    code, owner, previous = link
    if previous is not None:
        markup = {
            "inline_keyboard": [
                [
                    {
                        "text": "Chuyển liên kết",
                        "callback_data": confirmation_data("tg-link:", code.id, chat_id),
                    },
                    {
                        "text": "Hủy",
                        "callback_data": confirmation_data("tg-stop:", code.id, chat_id),
                    },
                ]
            ]
        }
        name = owner.full_name
        # Do not keep database locks while sending a network request.
        await db.rollback()
        await telegram_client.send_message(
            chat_id=str(chat_id),
            text=(
                "Telegram này đang liên kết với một tài khoản HealthGuard khác. "
                f"Tài khoản {name} CHƯA được liên kết. "
                "Bạn có muốn chuyển Telegram sang tài khoản vừa yêu cầu trên web không? "
                "Liên kết của tài khoản cũ sẽ được gỡ. Chỉ xác nhận nếu chính bạn vừa tạo mã."
            ),
            reply_markup=markup,
        )
        return "confirmation required"
    await finish_link(db, code, owner, chat_id)
    return "linked"


async def confirm_link(db: AsyncSession, data: str, chat_id: int, callback_id: str) -> str:
    try:
        action, ident, _ = data.split(":")
        action += ":"
        code_id = uuid.UUID(hex=ident)
        if action not in LINK_ACTIONS or not hmac.compare_digest(
            data,
            confirmation_data(action, code_id, chat_id),
        ):
            raise ValueError
    except (ValueError, TypeError):
        await telegram_client.answer_callback(callback_id, "Xác nhận không hợp lệ.")
        return "invalid confirmation"
    link = await locked_link(db, code_id, chat_id)
    if not link:
        await db.rollback()
        await telegram_client.answer_callback(
            callback_id, "Mã đã hết hạn hoặc đã dùng. Tạo liên kết mới trên web."
        )
        return "expired confirmation"
    code, owner, previous = link
    if action == "tg-stop:":
        code.used_at = datetime.now(UTC)
        await db.commit()
        await telegram_client.answer_callback(
            callback_id, "Đã hủy. Liên kết hiện tại được giữ nguyên."
        )
        return "link cancelled"
    await finish_link(db, code, owner, chat_id, previous)
    await telegram_client.answer_callback(callback_id, "Đã chuyển liên kết sang tài khoản mới.")
    return "linked"
