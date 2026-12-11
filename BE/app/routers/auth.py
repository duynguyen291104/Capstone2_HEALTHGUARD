from datetime import UTC, datetime, timedelta
from typing import Annotated
import time

import jwt
from fastapi import APIRouter, Cookie, Response, status
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload

from app.routers.admin import ADMIN_EMAIL
from app.audit import add_audit
from app.config import get_settings
from app.dependencies import CurrentUser, DbSession, GroupCtx, OwnerCtx
from app.errors import AppError
from app.models import (
    AuthSession,
    CareGroup,
    CareGroupMember,
    GroupRole,
    Invitation,
    TelegramLinkCode,
    User,
)
from app.schemas import (
    AccountRegister,
    AuthOut,
    CaregiverRegister,
    GroupSummary,
    LoginRequest,
    MessageOut,
    TelegramLinkOut,
    UserOut,
    ProfileUpdate,
    PasswordChange,
)
from app.security import (
    create_access_token,
    decode_access_token,
    hash_invitation_token,
    hash_password,
    generate_invitation_token,
    new_session_expiry,
    verify_password,
)
from app.services.telegram import telegram_client


router = APIRouter(prefix="/auth", tags=["auth"])
_telegram_test_times: dict[str, float] = {}


def normalize_email(email: str) -> str:
    return email.strip().lower()


def user_out(user: User) -> UserOut:
    settings = get_settings()
    return UserOut(
        id=user.id,
        system_role="ADMIN" if user.is_admin else "USER",
        email=user.email,
        full_name=user.full_name,
        phone=user.phone,
        telegram_linked=bool(user.telegram_chat_id),
        telegram_delivery_configured=bool(settings.telegram_bot_token),
        telegram_link_configured=bool(
            settings.telegram_bot_token
            and settings.telegram_bot_username
        ),
    )


async def auth_out(db: DbSession, user: User) -> AuthOut:
    memberships = (
        await db.scalars(
            select(CareGroupMember)
            .options(selectinload(CareGroupMember.group))
            .where(CareGroupMember.user_id == user.id)
            .order_by(CareGroupMember.joined_at)
        )
    ).all()
    groups = [
        GroupSummary(id=item.group_id, name=item.group.name, role=item.role) for item in memberships
    ]
    return AuthOut(
        user=user_out(user),
        groups=groups,
        default_group_id=groups[0].id if groups else None,
    )


def set_auth_cookie(response: Response, token: str) -> None:
    settings = get_settings()
    response.set_cookie(
        key=settings.cookie_name,
        value=token,
        max_age=settings.access_token_minutes * 60,
        httponly=True,
        secure=settings.cookie_secure,
        samesite=settings.cookie_samesite,
        path="/",
    )


async def create_login_session(db: DbSession, user: User, response: Response) -> None:
    expires_at = new_session_expiry()
    auth_session = AuthSession(user_id=user.id, expires_at=expires_at)
    db.add(auth_session)
    await db.flush()
    token = create_access_token(user.id, auth_session.id, expires_at)
    set_auth_cookie(response, token)


@router.post("/register", response_model=AuthOut, status_code=status.HTTP_201_CREATED)
async def register_account(payload: AccountRegister, response: Response, db: DbSession) -> AuthOut:
    email = normalize_email(str(payload.email))
    if email == ADMIN_EMAIL or await db.scalar(select(User.id).where(User.email == email)):
        raise AppError(409, "EMAIL_ALREADY_EXISTS", "Email này đã được sử dụng")

    user = User(
        email=email,
        full_name=payload.full_name.strip(),
        phone=(payload.phone.strip() or None) if payload.phone else None,
        password_hash=hash_password(payload.password),
    )
    try:
        db.add(user)
        await db.flush()
        await create_login_session(db, user, response)
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise AppError(409, "EMAIL_ALREADY_EXISTS", "Email này đã được sử dụng") from None
    return await auth_out(db, user)


@router.post("/register-caregiver", response_model=AuthOut, status_code=status.HTTP_201_CREATED)
async def register_caregiver(
    payload: CaregiverRegister, response: Response, db: DbSession
) -> AuthOut:
    email = normalize_email(str(payload.email))
    group_id = await db.scalar(
        select(Invitation.group_id)
        .where(Invitation.token_hash == hash_invitation_token(payload.invitation_token))
    )
    if group_id is None:
        raise AppError(400, "INVITATION_INVALID", "Lời mời không hợp lệ")
    # Same lock order as issuance/revocation/existing-account acceptance.
    await db.scalar(select(CareGroup.id).where(CareGroup.id == group_id).with_for_update())
    invitation = await db.scalar(
        select(Invitation)
        .where(Invitation.token_hash == hash_invitation_token(payload.invitation_token))
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    now = datetime.now(UTC)
    if not invitation:
        raise AppError(400, "INVITATION_INVALID", "Lời mời không hợp lệ")
    expires_at = invitation.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    if invitation.revoked_at or invitation.accepted_at:
        raise AppError(400, "INVITATION_UNAVAILABLE", "Lời mời đã được sử dụng hoặc thu hồi")
    if expires_at <= now:
        raise AppError(400, "INVITATION_EXPIRED", "Lời mời đã hết hạn")
    if invitation.email != email:
        raise AppError(403, "INVITATION_EMAIL_MISMATCH", "Email không khớp với lời mời")
    if email == ADMIN_EMAIL or await db.scalar(select(User.id).where(User.email == email)):
        raise AppError(409, "EMAIL_ALREADY_EXISTS", "Email này đã được sử dụng")

    user = User(
        email=email,
        full_name=payload.full_name.strip(),
        phone=(payload.phone.strip() or None) if payload.phone else None,
        password_hash=hash_password(payload.password),
    )
    try:
        db.add(user)
        await db.flush()
        db.add(
            CareGroupMember(
                group_id=invitation.group_id,
                user_id=user.id,
                role=GroupRole.CAREGIVER,
            )
        )
        invitation.accepted_at = now
        add_audit(
            db,
            group_id=invitation.group_id,
            actor_user_id=user.id,
            action="INVITATION_ACCEPTED",
            entity_type="invitation",
            entity_id=invitation.id,
            details={"caregiver_user_id": str(user.id)},
        )
        await create_login_session(db, user, response)
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise AppError(409, "REGISTRATION_CONFLICT", "Không thể sử dụng lời mời này") from None
    return await auth_out(db, user)


@router.post("/login", response_model=AuthOut)
async def login(payload: LoginRequest, response: Response, db: DbSession) -> AuthOut:
    # Competes with password change on the same row: an old password cannot
    # validate before a change and create a fresh session after revocation.
    user = await db.scalar(
        select(User)
        .where(User.email == (ADMIN_EMAIL if payload.email == "admin" else normalize_email(str(payload.email))))
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if payload.email == "admin" and user and not user.is_admin:
        raise AppError(401, "INVALID_CREDENTIALS", "Tài khoản hoặc mật khẩu không đúng")
    if user and user.is_admin and get_settings().environment == "production" and payload.password == "1":
        raise AppError(401, "INVALID_CREDENTIALS", "Tài khoản hoặc mật khẩu không đúng")
    if not user or not verify_password(payload.password, user.password_hash) or not user.is_active:
        raise AppError(401, "INVALID_CREDENTIALS", "Email hoặc mật khẩu không đúng")
    await create_login_session(db, user, response)
    await db.commit()
    return await auth_out(db, user)


@router.post("/logout", response_model=MessageOut)
async def logout(
    response: Response,
    db: DbSession,
    token: Annotated[str | None, Cookie(alias=get_settings().cookie_name)] = None,
) -> MessageOut:
    if token:
        try:
            user_id, session_id = decode_access_token(token)
        except (jwt.PyJWTError, ValueError, KeyError):
            pass  # Logout also clears an expired or malformed browser cookie.
        else:
            auth_session = await db.scalar(
                select(AuthSession)
                .where(AuthSession.id == session_id, AuthSession.user_id == user_id)
                .with_for_update()
            )
            if auth_session and auth_session.revoked_at is None:
                auth_session.revoked_at = datetime.now(UTC)
                await db.commit()
    response.delete_cookie(get_settings().cookie_name, path="/")
    return MessageOut(message="Đã đăng xuất")


@router.get("/me", response_model=AuthOut)
async def me(user: CurrentUser, db: DbSession, response: Response) -> AuthOut:
    response.headers["Cache-Control"] = "no-store"
    return await auth_out(db, user)


@router.post("/telegram-link", response_model=TelegramLinkOut)
async def create_telegram_link(user: CurrentUser, db: DbSession) -> TelegramLinkOut:
    settings = get_settings()
    if not settings.telegram_bot_username:
        raise AppError(503, "TELEGRAM_NOT_CONFIGURED", "Telegram Bot chưa được cấu hình")
    # Issuance and webhook consumption acquire locks in the same User -> Code
    # order. Generating a new link invalidates older unused browser links.
    await db.scalar(select(User.id).where(User.id == user.id).with_for_update())
    now = datetime.now(UTC)
    await db.execute(
        update(TelegramLinkCode)
        .where(TelegramLinkCode.user_id == user.id, TelegramLinkCode.used_at.is_(None))
        .values(used_at=now)
    )
    raw_code = generate_invitation_token()
    expires_at = now + timedelta(minutes=15)
    db.add(
        TelegramLinkCode(
            user_id=user.id,
            code_hash=hash_invitation_token(raw_code),
            expires_at=expires_at,
        )
    )
    await db.commit()
    return TelegramLinkOut(
        deep_link=f"https://t.me/{settings.telegram_bot_username}?start={raw_code}",
        expires_at=expires_at,
    )


@router.post("/telegram-test", response_model=MessageOut)
async def test_telegram_delivery(user: CurrentUser, context: OwnerCtx) -> MessageOut:
    if not get_settings().telegram_bot_token:
        raise AppError(503, "TELEGRAM_NOT_CONFIGURED", "Máy chủ chưa cấu hình bot Telegram.")
    if not user.telegram_chat_id:
        raise AppError(409, "TELEGRAM_NOT_LINKED", "Tài khoản HealthGuard đang đăng nhập chưa liên kết Telegram. Tạo liên kết mới và hoàn tất xác nhận trong bot.")
    now = time.monotonic()
    for ident, timestamp in list(_telegram_test_times.items()):
        if now - timestamp >= 20:
            del _telegram_test_times[ident]
    key = str(user.id)
    if key in _telegram_test_times:
        raise AppError(429, "TELEGRAM_TEST_RATE_LIMIT", "Chờ 20 giây trước khi gửi tin kiểm tra tiếp theo.")
    _telegram_test_times[key] = now
    result = await telegram_client.send_message(
        chat_id=user.telegram_chat_id,
        text=(f"HealthGuard — TIN KIỂM TRA KẾT NỐI\nTài khoản: {user.full_name}\n"
              "Đây là tin kiểm tra kết nối, không phải lời nhắc uống thuốc. "
              "Nếu bạn nhận được tin này, bot đã gửi được tới Telegram của tài khoản đang đăng nhập."),
    )
    if not result.delivered:
        raise AppError(502, "TELEGRAM_DELIVERY_FAILED", "Chưa gửi được tin kiểm tra. Kiểm tra kết nối mạng của máy chạy dự án, mở lại bot và chọn Start nếu bot đang bị chặn.", fields={"provider_error": result.error})
    return MessageOut(message="Telegram đã nhận tin kiểm tra cho tài khoản đang đăng nhập. Hãy mở cuộc trò chuyện với bot để kiểm tra. Nhắc thuốc và cảnh báo vẫn cần worker đang chạy.")


@router.patch("/me", response_model=AuthOut)
async def update_profile(payload: ProfileUpdate, user: CurrentUser, db: DbSession) -> AuthOut:
    user.full_name = payload.full_name
    user.phone = payload.phone or None
    await db.commit()
    return await auth_out(db, user)


@router.post("/change-password", response_model=MessageOut)
async def change_password(
    payload: PasswordChange, user: CurrentUser, db: DbSession, response: Response
) -> MessageOut:
    # Serialize changes so two requests cannot both validate an old password.
    locked_user = await db.scalar(
        select(User).where(User.id == user.id).with_for_update()
        .execution_options(populate_existing=True)
    )
    if not locked_user or not verify_password(payload.current_password, locked_user.password_hash):
        raise AppError(400, "INCORRECT_PASSWORD", "Mật khẩu hiện tại không đúng")
    if payload.current_password == payload.new_password:
        raise AppError(400, "PASSWORD_UNCHANGED", "Mật khẩu mới phải khác mật khẩu hiện tại")
    locked_user.password_hash = hash_password(payload.new_password)
    await db.execute(
        update(AuthSession).where(AuthSession.user_id == user.id, AuthSession.revoked_at.is_(None))
        .values(revoked_at=datetime.now(UTC))
    )
    await create_login_session(db, locked_user, response)
    await db.commit()
    return MessageOut(message="Đã đổi mật khẩu và đăng xuất các phiên đăng nhập khác")


@router.get("/fallguard-access")
async def fallguard_access(user: CurrentUser, context: GroupCtx) -> dict[str, str]:
    """Validate a current session and membership for the FallGuard service."""
    return {"user_id": str(user.id), "group_id": str(context.group_id), "role": context.role.value}
