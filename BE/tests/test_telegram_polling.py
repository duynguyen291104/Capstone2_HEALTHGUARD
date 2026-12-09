"""Receiver tests; provider requests and database work are replaced locally."""

from contextlib import asynccontextmanager

import httpx
import pytest

from app import telegram_polling as polling


class Provider:
    def __init__(self, responses):
        self.responses, self.requests = list(responses), []

    async def post(self, url, **kwargs):
        self.requests.append((url, kwargs))
        status, data = self.responses.pop(0)
        return httpx.Response(status, json=data, request=httpx.Request("POST", url))


async def test_initialization_preserves_pending_updates_and_validates_bot_identity():
    client = Provider(
        [(200, {"ok": True, "result": {"username": "Fictional_Bot"}}), (200, {"ok": True})]
    )
    await polling.initialise(client, "FAKE_TOKEN", "fictional_bot")
    assert client.requests[1][1]["json"] == {"drop_pending_updates": False}
    wrong = Provider([(200, {"ok": True, "result": {"username": "Other_Bot"}})])
    with pytest.raises(RuntimeError, match="USERNAME"):
        await polling.initialise(wrong, "FAKE_TOKEN", "fictional_bot")
    assert len(wrong.requests) == 1


async def test_messages_and_callbacks_share_dispatch_and_failed_update_is_not_acknowledged(
    monkeypatch,
):
    updates = [
        {"update_id": 10, "message": {"text": "/start example"}},
        {"update_id": 11, "callback_query": {"data": "tg-link:example:signature"}},
    ]
    client = Provider([(200, {"ok": True, "result": [update]}) for update in updates])
    received = []

    @asynccontextmanager
    async def session():
        yield object()

    async def dispatch(update, db):
        received.append(update)

    monkeypatch.setattr(polling, "process_telegram_update", dispatch)
    offset = await polling.poll_once(client, "FAKE_TOKEN", None, session)
    assert offset == 11
    offset = await polling.poll_once(client, "FAKE_TOKEN", offset, session)
    assert offset == 12 and received == updates
    assert client.requests[0][1]["json"]["allowed_updates"] == ["message", "callback_query"]
    assert client.requests[1][1]["json"]["offset"] == 11

    async def failed(update, db):
        raise OSError("Fictional temporary failure")

    monkeypatch.setattr(polling, "process_telegram_update", failed)
    with pytest.raises(OSError):
        await polling.poll_once(
            Provider([(200, {"ok": True, "result": [updates[1]]})]), "FAKE_TOKEN", 11, session
        )


async def test_409_stops_receiver_instead_of_silent_conflict_loop():
    with pytest.raises(RuntimeError, match="409"):
        await polling.poll_once(Provider([(409, {"ok": False})]), "FAKE_TOKEN", None)


def test_two_local_receivers_cannot_claim_the_same_bot():
    with polling.bot_lease("FAKE_TOKEN_FOR_EXCLUSIVE_LEASE_TEST"):
        with pytest.raises(RuntimeError, match="polling"):
            with polling.bot_lease("FAKE_TOKEN_FOR_EXCLUSIVE_LEASE_TEST"):
                pytest.fail("A second receiver acquired the bot")
