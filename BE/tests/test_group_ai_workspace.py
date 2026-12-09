"""AI opens for the current care group, without choosing or requiring an elder."""

import uuid
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlparse

import jwt
import pytest
from sqlalchemy import select

from app.config import get_settings
from app.models import CareGroupMember, FallGuardDelivery, GroupRole, User
from app.services.fallguard import dispatch_fallguard_notifications
from app.services.telegram import TelegramResult

KEY = "isolated-group-workspace-service-key-for-tests"
SERVICE = {"X-HealthGuard-Service-Key": KEY}


@pytest.fixture(autouse=True)
def configure(monkeypatch):
    monkeypatch.setattr(get_settings(), "fallguard_service_key", KEY)


async def create_group(client, email="workspace@example.com"):
    account = await client.post("/api/v1/auth/register", json={
        "full_name": "Workspace owner", "email": email, "password": "test-workspace-password",
    })
    assert account.status_code == 201, account.text
    group = await client.post("/api/v1/care-groups", json={"name": "Workspace family"})
    assert group.status_code == 201, group.text
    return account.json()["user"]["id"], {"X-Care-Group-ID": group.json()["id"]}


async def open_workspace(client, headers, section="/"):
    response = await client.post("/api/v1/fallguard-link", headers=headers, params={"section": section})
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    fragment = parse_qs(urlparse(response.json()["url"]).fragment)
    assert fragment["section"] == [section]
    return fragment["healthguard"][0]


@pytest.mark.parametrize("section", ["/", "/ask", "/analytics", "/home"])
async def test_opens_every_section_without_any_elder(client, section):
    owner_id, headers = await create_group(client)
    token = await open_workspace(client, headers, section)
    response = await client.post("/api/v1/integrations/fallguard/context", headers=SERVICE,
                                 json={"context_token": token})
    assert response.status_code == 200, response.text
    context = response.json()
    assert context["owner_user_id"] == owner_id
    assert context["group_id"] == headers["X-Care-Group-ID"]
    assert context["group_name"] == "Workspace family"
    assert context["elder_id"] is None and context["elder_name"] is None


async def test_group_alert_reaches_owner_and_rechecks_revoked_membership(client, db_factory, monkeypatch):
    owner_id, headers = await create_group(client)
    token = await open_workspace(client, headers)
    sent = []

    async def send(**kwargs):
        sent.append(kwargs)
        return TelegramResult(True, message_id="group-alert")

    monkeypatch.setattr("app.services.fallguard.telegram_client.send_message", send)
    async with db_factory() as db:
        (await db.get(User, uuid.UUID(owner_id))).telegram_chat_id = "12345"
        await db.commit()
    payload = {"context_token": token, "event_id": "FALL-GROUP", "stage": "initial", "text": "Test alert"}
    for _ in range(2):
        result = await client.post("/api/v1/integrations/fallguard/notify", headers=SERVICE, json=payload)
        assert result.status_code == 200, result.text
    async with db_factory() as db:
        await dispatch_fallguard_notifications(db, datetime.now(UTC) + timedelta(seconds=1))
        rows = (await db.scalars(select(FallGuardDelivery))).all()
        assert len(rows) == 1 and rows[0].elder_id is None and rows[0].delivered
    assert len(sent) == 1 and sent[0]["chat_id"] == "12345"
    assert "Workspace family" in sent[0]["text"]

    payload["event_id"] = "FALL-REVOKED"
    assert (await client.post("/api/v1/integrations/fallguard/notify", headers=SERVICE, json=payload)).status_code == 200
    async with db_factory() as db:
        member = await db.scalar(select(CareGroupMember).where(CareGroupMember.user_id == uuid.UUID(owner_id)))
        member.role = GroupRole.CAREGIVER
        await db.commit()
        await dispatch_fallguard_notifications(db, datetime.now(UTC) + timedelta(seconds=1))
    assert len(sent) == 1
    assert (await client.post("/api/v1/fallguard-link", headers=headers)).status_code == 403
    assert (await client.post("/api/v1/integrations/fallguard/context", headers=SERVICE,
                              json={"context_token": token})).status_code == 403


async def test_foreign_group_and_invalid_scope_are_rejected(client):
    owner_id, headers = await create_group(client)
    token = await open_workspace(client, headers)
    await create_group(client, "another-workspace@example.com")
    assert (await client.post("/api/v1/fallguard-link", headers=headers)).status_code == 403
    # A legacy malformed token cannot silently turn into a group-wide grant.
    claims = {"sub": owner_id, "group": headers["X-Care-Group-ID"], "aud": "healthguard-fallguard"}
    invalid = jwt.encode(claims, KEY, algorithm="HS256")
    for denied in (invalid, token[:-8] + "tampered"):
        result = await client.post("/api/v1/integrations/fallguard/context", headers=SERVICE,
                                   json={"context_token": denied})
        assert result.status_code == 403
