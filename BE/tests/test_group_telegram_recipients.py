import uuid

from app.config import get_settings
from app.models import User, CareGroup, CareGroupMember, GroupRole


async def test_group_recipient_lookup_requires_secret_and_only_returns_current_owners(
    client, db_factory, monkeypatch,
):
    monkeypatch.setattr(get_settings(), "telegram_webhook_secret", "private-service-secret")
    group_a, group_b = uuid.uuid4(), uuid.uuid4()
    async with db_factory() as db:
        owners = []
        for index in range(3):
            user = User(email=f"owner{index}@example.test", full_name="Test", password_hash="unused",
                        telegram_chat_id=str(100 + index))
            db.add(user)
            await db.flush()
            owners.append(user)
        db.add_all([CareGroup(id=group_a, name="A", created_by_user_id=owners[0].id),
                    CareGroup(id=group_b, name="B", created_by_user_id=owners[1].id)])
        await db.flush()
        db.add_all([CareGroupMember(group_id=group_a, user_id=owners[0].id, role=GroupRole.OWNER),
                    CareGroupMember(group_id=group_b, user_id=owners[1].id, role=GroupRole.OWNER),
                    CareGroupMember(group_id=group_a, user_id=owners[2].id, role=GroupRole.CAREGIVER)])
        await db.commit()
    url = f"/api/v1/integrations/telegram/group-recipients/{group_a}"
    assert (await client.get(url)).status_code == 401
    headers = {"X-Telegram-Bot-Api-Secret-Token": "private-service-secret"}
    response = await client.get(url, headers=headers)
    assert response.status_code == 200
    assert response.json()["chat_ids"] == ["100"]
    assert (await client.get(f"/api/v1/integrations/telegram/group-recipients/{group_b}", headers=headers)).json()["chat_ids"] == ["101"]
