import base64
import secrets
import uuid
from datetime import UTC, datetime
from typing import Annotated, Literal
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Header, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.config import get_settings
from app.dependencies import CurrentUser, DbSession, OwnerCtx
from app.errors import AppError, not_found
from app.models import ElderProfile, FallGuardDelivery
from app.services.fallguard import issue_context, resolve_context

router = APIRouter(tags=["fallguard-integration"])


def launch_url(token: str, section: str, response: Response):
    response.headers["Cache-Control"] = "no-store"
    fragment = urlencode({"healthguard": token, "section": section})
    return {"url": f"{get_settings().fallguard_browser_url.rstrip('/')}/healthguard-entry#{fragment}"}


@router.post("/fallguard-link")
async def create_workspace_link(
    context: OwnerCtx, user: CurrentUser, response: Response,
    section: Literal["/", "/ask", "/analytics", "/home"] = "/",
):
    return launch_url(issue_context(user.id, context.group_id), section, response)


def require_service_key(
    key: Annotated[str | None, Header(alias="X-HealthGuard-Service-Key")] = None,
):
    expected = get_settings().fallguard_service_key
    if (
        not expected
        or not key
        or not secrets.compare_digest(expected.encode("utf-8"), key.encode("utf-8"))
    ):
        raise AppError(403, "INVALID_AI_SERVICE_KEY", "AI service không hợp lệ")


@router.post("/elders/{elder_id}/fallguard-link")
async def create_link(
    elder_id: uuid.UUID, context: OwnerCtx, user: CurrentUser, db: DbSession, response: Response,
    section: Literal["/", "/ask", "/analytics", "/home"] = "/",
):
    elder = await db.scalar(
        select(ElderProfile).where(
            ElderProfile.id == elder_id,
            ElderProfile.group_id == context.group_id,
            ElderProfile.is_active.is_(True),
        )
    )
    if not elder:
        raise not_found("Hồ sơ người cao tuổi")
    token = issue_context(user.id, context.group_id, elder.id)
    return launch_url(token, section, response)


class ContextRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    context_token: str = Field(max_length=2048)
    chat_id: str | None = Field(default=None, max_length=64)


@router.post("/integrations/fallguard/context", dependencies=[Depends(require_service_key)])
async def check_context(body: ContextRequest, db: DbSession):
    owner, group, elder = await resolve_context(db, body.context_token)
    return {
        "elder_id": str(elder.id) if elder else None,
        "elder_name": elder.full_name if elder else None,
        "group_name": group.name,
        "owner_user_id": str(owner.id),
        "group_id": str(group.id),
        "authorized": body.chat_id is None
        or (bool(owner.telegram_chat_id) and owner.telegram_chat_id == body.chat_id),
    }


class FallMessage(ContextRequest):
    event_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_.-]+$")
    stage: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_:.-]+$")
    text: str = Field(min_length=1, max_length=4096)
    photo_base64: str | None = Field(default=None, max_length=7_000_000)
    reply_markup: dict | None = None


@router.post("/integrations/fallguard/notify", dependencies=[Depends(require_service_key)])
async def enqueue_alert(body: FallMessage, db: DbSession):
    owner, group, elder = await resolve_context(db, body.context_token)
    photo = None
    if body.photo_base64:
        try:
            photo = base64.b64decode(body.photo_base64, validate=True)
        except ValueError:
            raise AppError(422, "INVALID_PHOTO", "Ảnh cảnh báo không hợp lệ") from None
        if len(photo) > 5 * 1024 * 1024 or not photo.startswith(b"\xff\xd8\xff"):
            raise AppError(422, "INVALID_PHOTO", "Ảnh cảnh báo phải là JPEG tối đa 5 MB")
    insert = sqlite_insert if db.bind.dialect.name == "sqlite" else pg_insert
    await db.execute(
        insert(FallGuardDelivery)
        .values(
            id=uuid.uuid4(),
            event_id=body.event_id,
            stage=body.stage,
            owner_user_id=owner.id,
            elder_id=elder.id if elder else None,
            group_id=group.id,
            text=f"HealthGuard · {elder.full_name if elder else group.name}\n\n{body.text}"[:4096],
            photo=photo,
            reply_markup=body.reply_markup,
            attempts=0,
            delivered=False,
            next_attempt_at=datetime.now(UTC),
        )
        .on_conflict_do_nothing(index_elements=["event_id", "stage", "owner_user_id"])
    )
    await db.commit()
    return {"ok": True, "queued": True}
