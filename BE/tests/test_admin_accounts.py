import httpx
from sqlalchemy import select

from app.main import app
from app.models import CareGroupMember, GroupRole, User
from app.routers.admin import ensure_demo_admin

BASE = "/api/v1/admin/accounts"


async def test_admin_manages_accounts_without_group_membership(client, db_factory):
    async with db_factory() as db:
        await ensure_demo_admin(db)
        await ensure_demo_admin(db)
        admin = await db.scalar(select(User).where(User.is_admin.is_(True)))
        admin_id = str(admin.id)
    assert (await client.get(BASE)).status_code == 401
    guest = await client.post("/api/v1/auth/register", json={
        "email": "member@example.com", "full_name": "Mai", "phone": "0901234567",
        "password": "test-password123", "is_admin": True,
    })
    assert guest.status_code == 201
    account_id = guest.json()["user"]["id"]
    assert guest.json()["user"]["system_role"] == "USER"
    assert (await client.get(BASE)).status_code == 403
    assert (await client.put(f"{BASE}/{admin_id}/status", json={"is_active": False})).status_code == 403
    group = await client.post("/api/v1/care-groups", json={"name": "Gia đình Mai"})
    assert group.status_code == 201
    async with db_factory() as db:
        member = await db.scalar(select(CareGroupMember))
        member.role = GroupRole.CAREGIVER
        await db.commit()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as manager:
        login = await manager.post("/api/v1/auth/login", json={"email": "admin", "password": "1"})
        assert login.status_code == 200, login.text
        assert login.json()["user"]["system_role"] == "ADMIN"
        assert (await manager.get(BASE, params={"search": "Mai"})).json()["total"] == 1
        helpers = (await manager.get(BASE, params={"role": "CAREGIVER"})).json()
        assert [a["id"] for a in helpers["items"]] == [account_id]
        assert helpers["items"][0]["email"] == "member@example.com"
        assert helpers["items"][0]["phone"] == "0901234567"
        assert (await manager.get(BASE, params={"role": "OWNER"})).json()["total"] == 0
        profile_changes = {"full_name": "Mai Anh", "email": "other@example.com", "phone": "0900000000"}
        assert (await manager.patch(f"{BASE}/{account_id}", json=profile_changes)).status_code == 404
        assert (await manager.put(f"{BASE}/{account_id}/status", json={"is_active": False, **profile_changes})).status_code == 422
        assert (await client.get("/api/v1/auth/me")).status_code == 200
        assert (await manager.put(f"{BASE}/{account_id}/status", json={"is_active": False})).status_code == 204
        assert (await client.get("/api/v1/auth/me")).status_code == 401
        creds = {"email": "member@example.com", "password": "test-password123"}
        assert (await client.post("/api/v1/auth/login", json=creds)).status_code == 401
        assert (await manager.put(f"{BASE}/{account_id}/status", json={"is_active": True})).status_code == 204
        assert (await client.get("/api/v1/auth/me")).status_code == 401
        user = (await client.post("/api/v1/auth/login", json=creds)).json()["user"]
        assert user["full_name"] == "Mai"
        assert user["email"] == "member@example.com"
        assert user["phone"] == "0901234567"
        assert (await manager.put(f"{BASE}/{admin_id}/status", json={"is_active": False})).status_code == 404
