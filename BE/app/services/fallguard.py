"""Resolve fall recipients from authenticated care ownership, never AI chat IDs."""

from datetime import UTC, datetime, timedelta
import logging
import uuid

import jwt
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.errors import AppError
from app.models import CareGroupMember, ElderProfile, FallGuardDelivery, GroupRole, User
from app.services.telegram import telegram_client

AUDIENCE = "healthguard-fallguard"
LOGGER = logging.getLogger(__name__)


def issue_context(owner_id: uuid.UUID, group_id: uuid.UUID, elder_id: uuid.UUID) -> str:
    key = get_settings().fallguard_service_key
    if not key or len(key) < 32:
        raise AppError(503, "AI_NOT_CONFIGURED", "Hãy chạy dự án bằng --with-ai trước khi mở AI.")
    return jwt.encode(
        {"sub": str(owner_id), "group": str(group_id), "elder": str(elder_id), "aud": AUDIENCE},
        key,
        algorithm="HS256",
    )


async def resolve_context(db: AsyncSession, token: str) -> tuple[User, ElderProfile]:
    """The grant survives a long monitoring session; ownership is checked on every use.

    The launcher keeps a separate service key in ignored local runtime storage.
    It never shares the authentication JWT secret with the AI process.
    """
    try:
        claims = jwt.decode(
            token,
            get_settings().fallguard_service_key or "",
            algorithms=["HS256"],
            audience=AUDIENCE,
            options={"require": ["sub", "group", "elder", "aud"]},
        )
        owner_id, group_id, elder_id = (uuid.UUID(claims[k]) for k in ("sub", "group", "elder"))
    except (jwt.PyJWTError, ValueError, TypeError, KeyError):
        raise AppError(
            403, "INVALID_AI_CONTEXT", "Liên kết AI không hợp lệ. Hãy mở lại từ HealthGuard."
        ) from None
    row = (
        await db.execute(
            select(User, ElderProfile)
            .join(CareGroupMember, CareGroupMember.user_id == User.id)
            .join(ElderProfile, ElderProfile.group_id == CareGroupMember.group_id)
            .where(
                User.id == owner_id,
                User.is_active.is_(True),
                CareGroupMember.group_id == group_id,
                CareGroupMember.role == GroupRole.OWNER,
                ElderProfile.id == elder_id,
                ElderProfile.is_active.is_(True),
            )
        )
    ).first()
    if not row:
        raise AppError(
            403, "AI_OWNER_UNAVAILABLE", "Chủ nhóm hoặc hồ sơ không còn quyền nhận cảnh báo."
        )
    return row[0], row[1]


async def dispatch_fallguard_notifications(db: AsyncSession, now: datetime | None = None) -> int:
    now = now or datetime.now(UTC)
    rows = (
        await db.scalars(
            select(FallGuardDelivery)
            .where(
                FallGuardDelivery.delivered.is_(False),
                FallGuardDelivery.attempts < 3,
                FallGuardDelivery.next_attempt_at <= now,
            )
            .order_by(FallGuardDelivery.created_at)
            .limit(20)
            .with_for_update(skip_locked=True)
        )
    ).all()
    for row in rows:
        # Re-check current membership and linkage, including when a delivery is retried.
        owner = await db.scalar(
            select(User)
            .join(CareGroupMember, CareGroupMember.user_id == User.id)
            .join(ElderProfile, ElderProfile.group_id == CareGroupMember.group_id)
            .where(
                User.id == row.owner_user_id,
                User.is_active.is_(True),
                CareGroupMember.group_id == row.group_id,
                CareGroupMember.role == GroupRole.OWNER,
                ElderProfile.id == row.elder_id,
                ElderProfile.is_active.is_(True),
            )
        )
        if not owner:
            row.attempts, row.error = 3, "Owner or care profile no longer available"
            continue
        if row.photo:
            result = await telegram_client.send_photo(
                chat_id=owner.telegram_chat_id,
                text=row.text,
                photo=row.photo,
                reply_markup=row.reply_markup,
            )
        else:
            result = await telegram_client.send_message(
                chat_id=owner.telegram_chat_id, text=row.text, reply_markup=row.reply_markup
            )
        row.attempts += 1
        row.delivered, row.error, row.provider_message_id = (
            result.delivered,
            result.error,
            result.message_id,
        )
        if not result.delivered:
            LOGGER.warning(
                "Fall notification %s attempt %d failed: %s",
                row.event_id,
                row.attempts,
                result.error,
            )
        row.next_attempt_at = now + timedelta(seconds=15 * row.attempts)
    await db.commit()
    return len(rows)
