from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from app.models import ElderProfile


VALID = {
    "full_name": "Nguyễn Văn An",
    "date_of_birth": "1960-01-01",
    "sex": "MALE",
    "height_cm": "165.50",
    "weight_kg": "60.00",
    "mobility_level": "INDEPENDENT",
    "sleep_habits": "Ngủ 22h đến 6h",
    "emergency_contact_name": "Nguyễn Thị Bình",
    "emergency_contact_phone": "0912345678",
}


@pytest.fixture
async def owner(client):
    await client.post(
        "/api/v1/auth/register",
        json={
            "full_name": "Test owner",
            "email": "elder-validation@example.com",
            "password": "elder-validation-password",
        },
    )
    await client.post("/api/v1/care-groups", json={"name": "Test group"})


@pytest.mark.parametrize("missing", list(VALID))
async def test_api_rejects_every_missing_visible_field_and_creates_no_profile(
    client, db_factory, owner, missing
):
    response = await client.post(
        "/api/v1/elders", json={key: value for key, value in VALID.items() if key != missing}
    )
    assert response.status_code == 422
    assert any(field["field"] == missing for field in response.json()["error"]["fields"])
    async with db_factory() as db:
        assert await db.scalar(select(func.count()).select_from(ElderProfile)) == 0


@pytest.mark.parametrize(
    "phone",
    [
        "29292929",
        "9123456789",
        "091234567",
        "09123456789",
        "+84912345678",
        "091 234 5678",
        "0912abc678",
        "０９１２３４５６７８",
    ],
)
async def test_phone_contract_is_enforced_for_creation_and_update(client, owner, phone):
    created = await client.post("/api/v1/elders", json=VALID)
    assert created.status_code == 201
    assert (
        await client.post("/api/v1/elders", json={**VALID, "emergency_contact_phone": phone})
    ).status_code == 422
    assert (
        await client.patch(
            f"/api/v1/elders/{created.json()['id']}", json={"emergency_contact_phone": phone}
        )
    ).status_code == 422
    result = await client.get(f"/api/v1/elders/{created.json()['id']}")
    assert result.json()["emergency_contact_phone"] == VALID["emergency_contact_phone"]


@pytest.mark.parametrize(
    "field,value",
    [
        ("full_name", "   "),
        ("sex", "UNDISCLOSED"),
        ("sleep_habits", "   "),
        ("mobility_level", None),
        ("height_cm", 0),
        ("height_cm", 251),
        ("weight_kg", 0),
        ("weight_kg", 401),
        ("date_of_birth", "2026-02-30"),
    ],
)
async def test_incomplete_or_invalid_values_cannot_create_or_clear_a_profile(
    client, owner, field, value
):
    created = await client.post("/api/v1/elders", json=VALID)
    assert created.status_code == 201
    assert (await client.post("/api/v1/elders", json={**VALID, field: value})).status_code == 422
    assert (
        await client.patch(f"/api/v1/elders/{created.json()['id']}", json={field: value})
    ).status_code == 422


async def test_complete_profile_roundtrips_and_future_birth_date_is_rejected(client, owner):
    created = await client.post(
        "/api/v1/elders",
        json={**VALID, "full_name": "  Nguyễn Văn An  ", "sleep_habits": "  Ngủ đủ 8 giờ  "},
    )
    assert created.status_code == 201
    result = created.json()
    assert result["full_name"] == "Nguyễn Văn An" and result["sleep_habits"] == "Ngủ đủ 8 giờ"
    assert result["emergency_contact_phone"] == VALID["emergency_contact_phone"]
    future = (datetime.now(UTC) + timedelta(days=3)).date().isoformat()
    rejected = await client.post("/api/v1/elders", json={**VALID, "date_of_birth": future})
    assert rejected.status_code == 422
