from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.config import get_settings
from app.routers import fallguard


@pytest.mark.parametrize("ip", ["192.168.1.101", "10.0.0.2", "172.16.0.1", "172.31.255.254"])
def test_camera_accepts_lan_droidcam_sources(ip):
    options = fallguard.CameraOptions(device_code="test-camera-code", phone_ip=ip, camera_name="Phòng khách")
    assert str(options.phone_ip) == ip and options.phone_port == 4747


@pytest.mark.parametrize("ip", ["127.0.0.1", "169.254.169.254", "8.8.8.8", "0.0.0.0", "172.32.0.1", "phone.local", "http://192.168.1.101:4747/video"])
def test_camera_rejects_non_lan_sources(ip):
    with pytest.raises(ValueError):
        fallguard.CameraOptions(device_code="test-camera-code", phone_ip=ip)


def test_camera_keeps_device_authorization_and_forwards_only_validated_source(monkeypatch):
    import uuid
    monkeypatch.setattr(get_settings(), "fallguard_service_key", "fake-service-key-for-camera-source-test")
    monkeypatch.setattr(get_settings(), "fallguard_camera_code", "test-camera-code")
    upstream = AsyncMock(return_value={"session_id": "fake-session"})
    monkeypatch.setattr(fallguard, "call_ai", upstream)
    options = fallguard.CameraOptions(device_code="test-camera-code", phone_ip="192.168.1.101", camera_name="Phòng khách")
    elder_id, user_id = uuid.uuid4(), uuid.uuid4()
    coroutine = fallguard.start_camera(options, SimpleNamespace(elder=SimpleNamespace(id=elder_id, is_active=True)), SimpleNamespace(id=user_id), SimpleNamespace(commit=AsyncMock()))
    try:
        coroutine.send(None)
    except StopIteration as result:
        assert result.value == {"session_id": "fake-session"}
    finally:
        coroutine.close()
    body = upstream.await_args.kwargs["json"]
    assert body["phone_ip"] == "192.168.1.101" and body["phone_port"] == 4747
    assert body["camera_name"] == "Phòng khách" and body["user_id"] == str(user_id)
    assert "device_code" not in body
