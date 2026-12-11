import httpx

from fallguard.notifications.group_telegram import GroupTelegramNotifier
from fallguard.notifications.telegram import TelegramNotifier


def test_notifications_and_buttons_only_use_current_group_recipients(monkeypatch):
    requests = []
    current = ["owner-a"]
    original = httpx.Client

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"chat_ids": current.copy()})

    monkeypatch.setattr(httpx, "Client", lambda **kwargs: original(transport=httpx.MockTransport(handler)))
    sent = []
    monkeypatch.setattr(TelegramNotifier, "send_text", lambda self, text, **kwargs: sent.append(kwargs))
    notifier = GroupTelegramNotifier("group-a", "http://backend.test", {
        "FALLGUARD_TELEGRAM_BOT_TOKEN": "fake-token", "TELEGRAM_WEBHOOK_SECRET": "test-secret",
    }, enabled=True)
    assert notifier.all_chat_ids == ("owner-a",)
    notifier.send_text("test", chat_ids=["owner-a", "owner-b"])
    assert sent[-1]["chat_ids"] == ("owner-a",)
    current.clear()
    notifier.send_text("test", chat_ids=["owner-a"])
    assert sent[-1]["chat_ids"] == ()
    assert all(request.url.path.endswith("/group-a") for request in requests)
    assert requests[0].headers["X-Telegram-Bot-Api-Secret-Token"] == "test-secret"


def test_backend_failure_never_falls_back_to_global_telegram_contacts(monkeypatch):
    original = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: original(transport=httpx.MockTransport(
        lambda request: httpx.Response(503)
    )))
    notifier = GroupTelegramNotifier("a", "http://backend.test", {
        "FALLGUARD_TELEGRAM_BOT_TOKEN": "fake-token", "TELEGRAM_WEBHOOK_SECRET": "test-secret",
        "FALLGUARD_TELEGRAM_CHAT_ID": "other-group",
    }, enabled=True)
    assert notifier.chat_ids == ()
