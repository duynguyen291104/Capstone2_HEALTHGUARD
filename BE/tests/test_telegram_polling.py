"""Direct Telegram reception with immediate stubs; no provider traffic."""
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import httpx
import pytest

from app.config import get_settings
from app import telegram_polling as polling


def complete(coroutine):
    try:
        coroutine.send(None)
    except StopIteration as result:
        return result.value
    finally:
        coroutine.close()
    pytest.fail("An I/O stub unexpectedly yielded")


@pytest.fixture
def receiver(monkeypatch):
    @asynccontextmanager
    async def session():
        yield "fake-db"
    monkeypatch.setattr(polling, "SessionFactory", session)
    handler = AsyncMock()
    monkeypatch.setattr(polling, "process_telegram_update", handler)
    return handler


def test_polling_handles_commands_and_acknowledges_only_processed_updates(receiver, monkeypatch):
    updates = [{"update_id": 10, "message": {"text": "/start fictional-code"}}, {"update_id": 11}]
    request = AsyncMock(return_value=updates)
    monkeypatch.setattr(polling, "telegram_request", request)
    receiver.side_effect = [None, RuntimeError("fake database outage")]
    assert complete(polling.poll_once("fake-client", None)) == (11, True)
    payload = request.await_args.args[2]
    assert payload["allowed_updates"] == ["message"] and "offset" not in payload
    assert receiver.await_args_list[0].args == (updates[0], "fake-db")
    receiver.side_effect = None
    assert complete(polling.poll_once("fake-client", 11)) == (12, False)
    assert request.await_args.args[2]["offset"] == 11
    assert receiver.await_count == 3


def test_polling_ignores_invalid_or_already_acknowledged_update_ids(receiver, monkeypatch):
    request = AsyncMock(return_value=[None, {"update_id": True}, {"update_id": "8"}, {"update_id": 5}, {"update_id": 8}])
    monkeypatch.setattr(polling, "telegram_request", request)
    assert complete(polling.poll_once("fake-client", 7)) == (9, False)
    receiver.assert_awaited_once_with({"update_id": 8}, "fake-db")
    request.return_value = {"unexpected": "object"}
    with pytest.raises(RuntimeError, match="invalid updates"):
        complete(polling.poll_once("fake-client", 9))


@pytest.mark.parametrize("response", [
    httpx.Response(401, json={"ok": False, "description": "FAKE_TEST_TOKEN"}),
    httpx.Response(502, text="not JSON"),
    httpx.Response(200, json=[]),
])
def test_api_errors_never_expose_token_or_raw_provider_response(response, monkeypatch):
    monkeypatch.setattr(get_settings(), "telegram_bot_token", "FAKE_TEST_TOKEN")
    client = type("Client", (), {"post": AsyncMock(return_value=response)})()
    with pytest.raises(RuntimeError) as error:
        complete(polling.telegram_request(client, "getUpdates", {}))
    assert "FAKE_TEST_TOKEN" not in str(error.value)


def test_api_transport_error_is_sanitized(monkeypatch):
    monkeypatch.setattr(get_settings(), "telegram_bot_token", "FAKE_TEST_TOKEN")
    client = type("Client", (), {"post": AsyncMock(side_effect=httpx.ConnectError("https://api.telegram.org/botFAKE_TEST_TOKEN/getUpdates"))})()
    with pytest.raises(RuntimeError) as error:
        complete(polling.telegram_request(client, "getUpdates", {}))
    assert "FAKE_TEST_TOKEN" not in str(error.value)


def test_receiver_switches_off_webhook_without_discarding_pending_commands(monkeypatch):
    class Client:
        async def __aenter__(self): return self
        async def __aexit__(self, *_): return False
    monkeypatch.setattr(polling.httpx, "AsyncClient", lambda **_: Client())
    request = AsyncMock(return_value=True)
    monkeypatch.setattr(polling, "telegram_request", request)
    once = AsyncMock(side_effect=[(100, False), KeyboardInterrupt])
    monkeypatch.setattr(polling, "poll_once", once)
    with pytest.raises(KeyboardInterrupt):
        complete(polling.run_forever())
    assert request.await_args.args[1:] == ("deleteWebhook", {"drop_pending_updates": False})
    assert once.await_args_list[0].args[1] is None
    assert once.await_args_list[1].args[1] == 100
