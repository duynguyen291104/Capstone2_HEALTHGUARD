"""Actual HealthGuard sessions and roles at the unchanged AI application's boundary."""

import importlib.util
from pathlib import Path
from urllib.parse import parse_qs, urlparse
import uuid
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select

from app.config import get_settings
from app.main import app as backend
from app.models import CareGroupMember, GroupRole
from test_medication_regressions import setup_schedule

spec = importlib.util.spec_from_file_location(
    "owner_ai_gateway", Path(__file__).resolve().parents[2] / "healthguard_ai_gateway.py"
)
gateway_module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gateway_module)
KEY = "owner-gateway-test-service-key-longer-than-32-characters"


@pytest.fixture
async def portal(client, db_factory, monkeypatch):
    monkeypatch.setattr(get_settings(), "fallguard_service_key", KEY)
    group, schedule, owner_id = await setup_schedule(client)
    response = await client.post(
        f"/api/v1/elders/{schedule['elder_id']}/fallguard-link", headers=group
    )
    token = parse_qs(urlparse(response.json()["url"]).fragment)["healthguard"][0]
    name = get_settings().cookie_name
    owner_cookie = f"{name}={client.cookies.get(name)}"
    await client.post(
        "/api/v1/auth/register",
        json={
            "full_name": "Assigned caregiver",
            "email": "gateway-caregiver@example.com",
            "password": "gateway-test-password",
        },
    )
    caregiver_cookie = f"{name}={client.cookies.get(name)}"
    async with db_factory() as db:
        from app.models import User

        caregiver = await db.scalar(
            select(User).where(User.email == "gateway-caregiver@example.com")
        )
        db.add(
            CareGroupMember(
                group_id=uuid.UUID(group["X-Care-Group-ID"]),
                user_id=caregiver.id,
                role=GroupRole.CAREGIVER,
            )
        )
        await db.commit()
    inner = FastAPI()
    hits = []

    @inner.get("/{path:path}")
    async def page(request: Request, path: str):
        hits.append(path)
        return {"path": request.url.path, "context": request.headers.get("X-HealthGuard-Context")}

    @inner.post("/v1/integrations/telegram/update")
    async def callback(request: Request):
        if request.headers.get("X-HealthGuard-Service-Key") != KEY:
            return JSONResponse({"detail": "Invalid service key"}, status_code=403)
        return {"handled": True}

    wrapper = gateway_module.OwnerOnlyFallGuard(
        inner,
        api_url="http://testserver",
        service_key=KEY,
        cookie_name=name,
        transport=httpx.ASGITransport(app=backend),
    )
    return wrapper, owner_cookie, caregiver_cookie, token, hits, owner_id


@pytest.mark.parametrize(
    "path",
    ["/", "/ask", "/analytics", "/home", "/v1/events", "/v1/live/status", "/static/shell.js"],
)
async def test_caregiver_cannot_open_any_ai_page_api_or_asset(portal, path):
    wrapper, _, caregiver, token, hits, _ = portal
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=wrapper), base_url="http://ai-test"
    ) as client:
        response = await client.get(
            path,
            headers={
                "Cookie": f"{caregiver}; healthguard_ai_context={token}",
                "X-HealthGuard-Context": token,
            },
        )
    assert response.status_code == 403 and hits == []


async def test_owner_can_use_all_four_pages_and_profile_cookie_overrides_forged_header(portal):
    wrapper, owner, _, token, hits, _ = portal
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=wrapper), base_url="http://ai-test"
    ) as client:
        for path in ("/", "/ask", "/analytics", "/home"):
            response = await client.get(
                path,
                headers={
                    "Cookie": f"{owner}; healthguard_ai_context={token}",
                    "X-HealthGuard-Context": "forged-other-profile",
                },
            )
            assert response.status_code == 200 and response.json()["context"] == token
            assert response.headers["cache-control"] == "private, no-store"
    assert hits == ["", "ask", "analytics", "home"]


async def test_entry_sets_http_only_grant_and_never_accepts_external_redirect(portal):
    wrapper, owner, caregiver, token, _, _ = portal
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=wrapper), base_url="http://ai-test"
    ) as client:
        assert (
            await client.get("/healthguard-entry", headers={"Cookie": caregiver})
        ).status_code == 403
        assert (
            await client.get("/healthguard-entry", headers={"Cookie": owner})
        ).status_code == 200
        response = await client.post(
            "/healthguard-session",
            headers={"Cookie": owner},
            json={"context_token": token, "target": "/home"},
        )
        assert response.status_code == 200 and response.json()["target"] == "/home"
        assert (
            "HttpOnly" in response.headers["set-cookie"]
            and "SameSite=strict" in response.headers["set-cookie"]
        )
        invalid = await client.post(
            "/healthguard-session",
            headers={"Cookie": owner},
            json={"context_token": token, "target": "https://other.example"},
        )
        assert invalid.status_code == 422
        copied = await client.post(
            "/healthguard-session",
            headers={"Cookie": caregiver},
            json={"context_token": token, "target": "/"},
        )
        assert copied.status_code == 403


async def test_logout_and_owner_demotion_revoke_ai_access_immediately(portal, db_factory):
    wrapper, owner, _, token, _, owner_id = portal
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=wrapper), base_url="http://ai-test"
    ) as client:
        assert (
            await client.get("/ask", headers={"Cookie": f"healthguard_ai_context={token}"})
        ).status_code == 401
        async with db_factory() as db:
            member = await db.scalar(
                select(CareGroupMember).where(CareGroupMember.user_id == uuid.UUID(owner_id))
            )
            member.role = GroupRole.CAREGIVER
            await db.commit()
        assert (
            await client.get("/ask", headers={"Cookie": f"{owner}; healthguard_ai_context={token}"})
        ).status_code == 403


async def test_caregiver_cannot_open_ai_websocket_but_internal_callbacks_keep_working(portal):
    wrapper, _, caregiver, token, hits, _ = portal
    messages = []

    async def receive():
        return {"type": "websocket.connect"}

    async def send(message):
        messages.append(message)

    await wrapper(
        {
            "type": "websocket",
            "path": "/v1/live/ws",
            "headers": [(b"cookie", f"{caregiver}; healthguard_ai_context={token}".encode())],
        },
        receive,
        send,
    )
    assert messages == [{"type": "websocket.close", "code": 4403}] and hits == []
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=wrapper), base_url="http://ai-test"
    ) as client:
        assert (await client.post("/v1/integrations/telegram/update", json={})).status_code == 403
        assert (
            await client.post(
                "/v1/integrations/telegram/update",
                json={},
                headers={"X-HealthGuard-Service-Key": KEY},
            )
        ).json()["handled"] is True


async def test_another_owner_cannot_reuse_the_profile_grant(portal, client):
    wrapper, _, _, token, hits, _ = portal
    response = await client.post(
        "/api/v1/auth/register",
        json={
            "full_name": "Other owner",
            "email": "other-gateway-owner@example.com",
            "password": "other-gateway-password",
        },
    )
    assert response.status_code == 201
    assert (
        await client.post("/api/v1/care-groups", json={"name": "Other group"})
    ).status_code == 201
    name = get_settings().cookie_name
    cookie = f"{name}={client.cookies.get(name)}; healthguard_ai_context={token}"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=wrapper), base_url="http://ai-test"
    ) as ai:
        assert (await ai.get("/ask", headers={"Cookie": cookie})).status_code == 403
    assert hits == []


async def test_profile_cannot_change_during_another_live_camera_session(portal):
    wrapper, owner, _, token, _, _ = portal
    monitor = SimpleNamespace(running=True, status=lambda: {"person_id": "other-profile"})
    wrapper.app.state.live_monitor = monitor
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=wrapper), base_url="http://ai-test"
    ) as ai:
        denied = await ai.post(
            "/healthguard-session", headers={"Cookie": owner}, json={"context_token": token}
        )
        assert denied.status_code == 409 and "set-cookie" not in denied.headers
        monitor.running = False
        assert (
            await ai.post(
                "/healthguard-session", headers={"Cookie": owner}, json={"context_token": token}
            )
        ).status_code == 200


async def test_group_workspace_can_reopen_all_sections_while_its_camera_runs(portal, client):
    wrapper, owner, _, _, hits, owner_id = portal
    response = await client.post("/api/v1/fallguard-link", headers={"Cookie": owner})
    assert response.status_code == 200, response.text
    token = parse_qs(urlparse(response.json()["url"]).fragment)["healthguard"][0]
    context = await client.post(
        "/api/v1/integrations/fallguard/context",
        headers={"X-HealthGuard-Service-Key": KEY}, json={"context_token": token},
    )
    info = context.json()
    assert info["owner_user_id"] == owner_id and info["elder_id"] is None
    monitor = SimpleNamespace(running=True, status=lambda: {"person_id": f"group:{info['group_id']}"})
    wrapper.app.state.live_monitor = monitor
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=wrapper), base_url="http://ai-test"
    ) as ai:
        for section in ("/", "/ask", "/analytics", "/home"):
            opened = await ai.post(
                "/healthguard-session", headers={"Cookie": owner},
                json={"context_token": token, "target": section},
            )
            assert opened.status_code == 200, opened.text
            page = await ai.get(section, headers={"Cookie": f"{owner}; healthguard_ai_context={token}"})
            assert page.status_code == 200 and page.json()["context"] == token
        monitor.status = lambda: {"person_id": "group:another-family"}
        assert (await ai.post(
            "/healthguard-session", headers={"Cookie": owner}, json={"context_token": token},
        )).status_code == 409
    assert hits == ["", "ask", "analytics", "home"]
