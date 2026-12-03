"""Exercise the camera session registry without physical phones or network I/O."""
from types import SimpleNamespace
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from fastapi import HTTPException
from starlette.requests import Request

import healthguard_service as service


def complete(coroutine):
    try:
        coroutine.send(None)
    except StopIteration as result:
        return result.value
    finally:
        coroutine.close()
    pytest.fail("Unexpected asynchronous I/O")


@pytest.fixture
def cameras(monkeypatch):
    jobs = []
    class Thread:
        def __init__(self, *, target, args, **_):
            self.target, self.args = target, args
        def start(self):
            jobs.append(self)
    monkeypatch.setattr(service.threading, "Thread", Thread)
    app = service.create_app("test-service-key-for-four-cameras-only")
    endpoints = {route.path: route.endpoint for route in app.routes}
    return SimpleNamespace(app=app, endpoints=endpoints, jobs=jobs)


def spec(ip="192.168.1.101", **kwargs):
    return service.CameraStart(elder_id=uuid4(), user_id=uuid4(), phone_ip=ip, **kwargs)


def test_four_fragmented_mjpeg_streams_keep_their_own_frames(monkeypatch):
    np = service.np
    @contextmanager
    def stream(method, url, **kwargs):
        tone = int(url.split(":")[1].split(".")[-1])
        jpeg = service.cv2.imencode(".jpg", np.full((32, 48, 3), tone, np.uint8))[1].tobytes()
        chunks = [b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + jpeg[:1], jpeg[1:-1],
                  jpeg[-1:] + b"\r\n--frame\r\n\r\n" + jpeg]
        yield SimpleNamespace(status_code=200, headers={"content-type": "multipart/x-mixed-replace"},
                              iter_bytes=lambda: iter(chunks))
    monkeypatch.setattr(service.httpx, "stream", stream)
    def read(tone):
        frames = service.phone_frames(f"http://192.168.1.{tone}:4747/video")
        try:
            for _ in range(2):
                assert int(next(frames).mean()) == tone
        finally:
            frames.close()
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(read, (40, 80, 120, 160)))


def access(camera, started):
    return service.CameraAccess(elder_id=camera.elder_id, user_id=camera.user_id, session_id=started["session_id"])


def request(action):
    return Request({"type": "http", "method": "POST", "path": f"/camera/{action}", "headers": []})


def test_four_distinct_phones_run_and_fifth_or_duplicate_source_is_rejected(cameras):
    first = spec()
    started = cameras.endpoints["/camera/start"](first)
    assert cameras.endpoints["/health"]()["max_cameras"] == 4
    with pytest.raises(HTTPException) as duplicate:
        cameras.endpoints["/camera/start"](spec())
    assert duplicate.value.status_code == 409
    sessions = [started]
    for phone in range(102, 105):
        sessions.append(cameras.endpoints["/camera/start"](spec(f"192.168.1.{phone}")))
    assert len({entry["session_id"] for entry in sessions}) == 4
    assert len(cameras.jobs) == 4
    with pytest.raises(HTTPException) as fifth:
        cameras.endpoints["/camera/start"](spec("192.168.1.105"))
    assert fifth.value.status_code == 409


def test_stop_and_ownership_are_isolated_per_camera(cameras, monkeypatch):
    first, second = spec(), spec("192.168.1.102")
    start = cameras.endpoints["/camera/start"]
    one, two = start(first), start(second)
    status = cameras.endpoints["/camera/status"]
    unauthorized = access(first, one).model_copy(update={"user_id": uuid4()})
    with pytest.raises(HTTPException) as denied:
        status(unauthorized, request("stop"))
    assert denied.value.status_code == 404
    assert status(access(first, one), request("stop"))["status"] == "stopped"
    assert status(access(second, two), request("status"))["status"] == "starting"
    monkeypatch.setattr(service, "build_pipeline", lambda _: SimpleNamespace(pose_estimator=SimpleNamespace(close=lambda: None)))
    # Finish the stopped worker and verify its slot/source become reusable.
    cameras.jobs[0].target(*cameras.jobs[0].args)
    again = start(first)
    assert again["session_id"] != one["session_id"]
    assert status(access(second, two), request("status"))["status"] == "starting"


def test_failed_network_capture_does_not_affect_other_sessions_and_has_timeouts(cameras, monkeypatch):
    opened = []
    def capture(method, url, **options):
        opened.append((method, url, options))
        raise service.httpx.ConnectTimeout("test phone offline")
    monkeypatch.setattr(service, "build_pipeline", lambda _: SimpleNamespace(pose_estimator=SimpleNamespace(close=lambda: None)))
    monkeypatch.setattr(service.httpx, "stream", capture)
    one_spec, two_spec = spec(camera_name="Phòng khách"), spec("192.168.1.102")
    one = cameras.endpoints["/camera/start"](one_spec)
    two = cameras.endpoints["/camera/start"](two_spec)
    cameras.jobs[0].target(*cameras.jobs[0].args)
    status = cameras.endpoints["/camera/status"]
    assert status(access(one_spec, one), request("status"))["status"] == "failed"
    assert status(access(two_spec, two), request("status"))["status"] == "starting"
    method, url, options = opened[0]
    assert method == "GET" and url == "http://192.168.1.101:4747/video"
    assert options["timeout"].read and options["timeout"].connect
    assert not options["follow_redirects"]


def test_lease_expiry_and_shutdown_stop_sessions(cameras, monkeypatch):
    context = cameras.app.router.lifespan_context(cameras.app)
    complete(context.__aenter__())
    try:
        one_spec = spec()
        started = cameras.endpoints["/camera/start"](one_spec)
        cameras.jobs[0].args[2]["deadline"] = 0
        monkeypatch.setattr(service, "build_pipeline", lambda _: SimpleNamespace(pose_estimator=SimpleNamespace(close=lambda: None)))
        cameras.jobs[0].target(*cameras.jobs[0].args)
        assert cameras.endpoints["/camera/status"](access(one_spec, started), request("status"))["status"] == "stopped"
        cameras.endpoints["/camera/start"](spec("192.168.1.102"))
    finally:
        complete(context.__aexit__(None, None, None))
    assert all(job.args[2]["stop"] for job in cameras.jobs)


def test_video_cannot_take_resources_from_running_cameras(cameras):
    cameras.endpoints["/camera/start"](spec())
    with pytest.raises(HTTPException) as busy:
        complete(cameras.endpoints["/video"](None, suffix=".mp4", profile="normal"))
    assert busy.value.status_code == 409


@pytest.mark.parametrize("ip", ["127.0.0.1", "169.254.169.254", "8.8.8.8", "0.0.0.0", "172.32.0.1", "phone.local", "http://192.168.1.101/video"])
def test_camera_sources_are_limited_to_private_lan_addresses(ip):
    with pytest.raises(ValueError):
        spec(ip)


def test_local_webcam_remains_available_and_droidcam_ports_are_validated():
    value = service.CameraStart(elder_id=uuid4(), user_id=uuid4(), index=3)
    assert value.source == 3
    for port in [0, 65536]:
        with pytest.raises(ValueError):
            spec(phone_port=port)
