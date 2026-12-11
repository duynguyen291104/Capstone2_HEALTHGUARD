import httpx
import pytest

from fallguard.notifications.telegram_bridge import TelegramLinkForwarder


def test_forwarder_authenticates_and_does_not_ignore_backend_failure(monkeypatch):
    requests = []
    statuses = [200, 503]

    def handle(request):
        requests.append(request)
        return httpx.Response(statuses.pop(0), json={"message": "linked"})

    original = httpx.Client
    monkeypatch.setattr(
        httpx, "Client", lambda **kwargs: original(transport=httpx.MockTransport(handle))
    )
    forward = TelegramLinkForwarder("http://localhost/webhook", "test-secret")
    forward({"update_id": 1, "message": {"text": "/start test-code"}})
    assert requests[0].headers["X-Telegram-Bot-Api-Secret-Token"] == "test-secret"
    with pytest.raises(httpx.HTTPStatusError):
        forward({"update_id": 2})
