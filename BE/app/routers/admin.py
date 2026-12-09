import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import selectinload

from app.dependencies import CurrentUser, DbSession
from app.errors import forbidden, not_found
from app.models import AuthSession, CareGroupMember, GroupRole, User
from app.schemas import ProfileUpdate
from app.security import hash_password

router = APIRouter(prefix="/admin", tags=["admin"])
ADMIN_EMAIL = "admin@healthguard.example"


async def ensure_demo_admin(db):
    if await db.scalar(select(User.id).where(User.email == ADMIN_EMAIL)):
        return
    insert = sqlite_insert if db.get_bind().dialect.name == "sqlite" else pg_insert
    await db.execute(insert(User).values(
        email=ADMIN_EMAIL, full_name="Quản trị viên", password_hash=hash_password("1"), is_admin=True
    ).on_conflict_do_nothing(index_elements=["email"]))
    await db.commit()


def require_admin(user: CurrentUser):
    if not user.is_admin:
        raise forbidden("Chỉ quản trị viên được quản lý tài khoản.")
    return user


Admin = Annotated[User, Depends(require_admin)]


class AccountStatus(BaseModel):
    model_config = ConfigDict(extra="forbid")
    is_active: bool


@router.get("/accounts")
async def accounts(admin: Admin, db: DbSession, search: str = Query("", max_length=150),
                   role: GroupRole | None = None, page: int = Query(1, ge=1, le=1000000)):
    filters = [User.is_admin.is_(False)]
    if search.strip():
        term = search.strip().lower()
        filters.append(or_(func.lower(User.email).contains(term, autoescape=True),
                           func.lower(User.full_name).contains(term, autoescape=True)))
    if role:
        filters.append(User.memberships.any(CareGroupMember.role == role))
    total = await db.scalar(select(func.count(User.id)).where(*filters))
    rows = await db.scalars(select(User).where(*filters).options(selectinload(User.memberships))
                            .order_by(User.full_name, User.id).limit(25).offset((page - 1) * 25))
    return {"total": total, "items": [
        {"id": u.id, "email": u.email, "full_name": u.full_name, "phone": u.phone,
         "is_active": u.is_active, "roles": sorted({m.role.value for m in u.memberships})}
        for u in rows
    ]}


async def managed_account(account_id: uuid.UUID, db: DbSession):
    user = await db.scalar(select(User).where(User.id == account_id, User.is_admin.is_(False)).with_for_update())
    if user is None:
        raise not_found("Tài khoản")
    return user


@router.patch("/accounts/{account_id}", status_code=204)
async def edit_account(account_id: uuid.UUID, body: ProfileUpdate, admin: Admin, db: DbSession):
    user = await managed_account(account_id, db)
    user.full_name, user.phone = body.full_name, body.phone or None
    await db.commit()


@router.put("/accounts/{account_id}/status", status_code=204)
async def set_status(account_id: uuid.UUID, body: AccountStatus, admin: Admin, db: DbSession):
    user = await managed_account(account_id, db)
    user.is_active = body.is_active
    if not body.is_active:
        await db.execute(update(AuthSession).where(AuthSession.user_id == user.id,
                         AuthSession.revoked_at.is_(None)).values(revoked_at=datetime.now(UTC)))
    await db.commit()
