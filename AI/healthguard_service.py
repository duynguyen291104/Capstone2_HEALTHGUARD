"""Private inference adapter. The standalone FallGuard CLI remains unchanged."""
from __future__ import annotations

import base64
import hmac
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from ipaddress import IPv4Address, IPv4Network
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

import cv2
import httpx
import numpy as np
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field, field_validator
from starlette.concurrency import run_in_threadpool

from fallguard.cli import _runtime_components
from fallguard.config import load_config
from fallguard.domain import SystemState
from fallguard.inference.pipeline import InferencePipeline, VideoInferenceResult
from fallguard.inference.state_machine import FallStateMachine

ROOT = Path(__file__).resolve().parent
CHECKPOINT = ROOT / "artifacts/urfd_preview_gru/best.pt"
POSE = ROOT / "data/models/pose_landmarker_full.task"
MAX_BYTES = 50 * 1024 * 1024
VIDEO_SUFFIXES = {".mp4", ".avi", ".mov", ".mkv", ".webm", ".m4v"}
LEASE_SECONDS = 25
MAX_CAMERAS = 4
LAN_NETWORKS = tuple(IPv4Network(value) for value in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


class CameraStart(BaseModel):
    elder_id: uuid.UUID
    user_id: uuid.UUID
    index: int = Field(default=0, ge=0, le=9)
    notify: bool = False
    phone_ip: IPv4Address | None = None
    phone_port: int = Field(default=4747, ge=1, le=65535)
    camera_name: str = Field(default="Camera", min_length=1, max_length=80)

    @field_validator("phone_ip")
    @classmethod
    def private_phone(cls, value):
        if value is not None and not any(value in network for network in LAN_NETWORKS):
            raise ValueError("DroidCam requires a private Wi-Fi IPv4 address")
        return value

    @property
    def source(self) -> int | str:
        return f"http://{self.phone_ip}:{self.phone_port}/video" if self.phone_ip else self.index


class CameraAccess(BaseModel):
    elder_id: uuid.UUID
    user_id: uuid.UUID
    session_id: uuid.UUID


def build_pipeline(settings):
    if not CHECKPOINT.is_file() or not POSE.is_file():
        raise RuntimeError("Missing trusted FallGuard assets")
    classifier, pose, adapter = _runtime_components(settings, checkpoint=CHECKPOINT, pose_model=POSE)
    return InferencePipeline(
        classifier=classifier, pose_estimator=pose,
        state_machine=FallStateMachine(settings.event_detection),
        window_size=settings.data.window_size, stride=settings.data.stride, window_adapter=adapter,
    )


def detect_video_profile(source: Path) -> Literal["normal", "urfd"]:
    """URFD cam0 pairs a 4:3 grayscale depth view with a 4:3 color view."""
    capture = cv2.VideoCapture(str(source))
    try:
        for _ in range(3):
            ok, frame = capture.read()
            if not ok:
                return "normal"
            height, width = frame.shape[:2]
            if abs(width / height - 8 / 3) > 0.03:
                return "normal"
            thumbnail = cv2.resize(frame, (160, 60), interpolation=cv2.INTER_AREA)
            depth, color = thumbnail[:, :78], thumbnail[:, 82:]
            if depth.std() < 12 or np.ptp(depth, axis=2).mean() > 2 or np.ptp(color, axis=2).mean() < 5:
                return "normal"
        return "urfd"
    finally:
        capture.release()


def video_assessment(result: VideoInferenceResult) -> dict:
    """Summarize the whole clip, including candidates that never became alerts."""
    if not result.prediction_count or not result.pose_frame_count:
        return {"event_ids": [], "outcome": "insufficient", "signal_ms": None}
    confirmed = {}
    first_candidate_ms = None
    for point in result.timeline:
        event = point.get("event") or {}
        state = event.get("state")
        if state == SystemState.CONFIRMED_FALL.value and event.get("event_id"):
            confirmed.setdefault(event["event_id"], point["timestamp_ms"])
        elif (first_candidate_ms is None and point["pose_detected"]
              and state in (SystemState.POSSIBLE_FALL.value, SystemState.VERIFYING.value)):
            first_candidate_ms = point["timestamp_ms"]

    for event in result.events:
        if event.get("state") == SystemState.CONFIRMED_FALL.value and event.get("event_id"):
            confirmed.setdefault(event["event_id"], event["timestamp_ms"])
    if confirmed:
        outcome, timestamp = "confirmed", min(confirmed.values())
    elif first_candidate_ms is not None:
        outcome, timestamp = "suspected", first_candidate_ms
    elif result.pose_frame_count * 2 < result.sampled_frame_count:
        # Missing poses are zero-filled by the temporal model. A prediction from
        # a mostly unobserved clip is insufficient evidence for a negative result.
        outcome, timestamp = "insufficient", None
    else:
        outcome, timestamp = "no_signal", None
    return {"event_ids": sorted(confirmed), "outcome": outcome, "signal_ms": timestamp}


def jpeg_snapshot(frame) -> str:
    height, width = frame.shape[:2]
    scale = min(1.0, 640 / max(height, width))
    if scale < 1:
        frame = cv2.resize(frame, (max(1, round(width * scale)), max(1, round(height * scale))), interpolation=cv2.INTER_AREA)
    ok, encoded = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 78])
    if not ok:
        raise ValueError("Could not encode snapshot")
    return base64.b64encode(encoded).decode("ascii")


class VideoEvidence:
    def __init__(self):
        self.confirmed = {}
        self.candidate = None

    def capture(self, frame, point):
        event = point.event
        if event is None:
            return
        if event.state == SystemState.CONFIRMED_FALL and event.event_id and event.event_id not in self.confirmed:
            self.confirmed[event.event_id] = {"event_id": event.event_id, "outcome": "confirmed",
                                              "clip_ms": point.timestamp_ms, "snapshot": jpeg_snapshot(frame)}
        elif (self.candidate is None and point.pose is not None
              and event.state in (SystemState.POSSIBLE_FALL, SystemState.VERIFYING)):
            self.candidate = {"event_id": f"SUS-{uuid.uuid4().hex}", "outcome": "suspected",
                              "clip_ms": point.timestamp_ms, "snapshot": jpeg_snapshot(frame)}

    def records(self, outcome):
        if outcome == "confirmed":
            return list(self.confirmed.values())
        if outcome == "suspected" and self.candidate:
            return [self.candidate]
        return []


class DroidCamError(Exception):
    pass


def phone_frames(url: str):
    """Decode the phone's HTTP MJPEG stream, including fragmented multipart frames."""
    try:
        with httpx.stream("GET", url, timeout=httpx.Timeout(7, connect=5), trust_env=False,
                          follow_redirects=False) as stream:
            if stream.status_code != 200:
                help_text = {
                    401: "Luồng hình yêu cầu đăng nhập.",
                    403: "Điện thoại từ chối truy cập luồng hình.",
                    404: "Dịch vụ ở IP và port này không cung cấp đường dẫn /video.",
                    409: "Điện thoại đang bận. Hãy dừng kết nối trong PC Client rồi thử lại.",
                    503: "Camera chưa sẵn sàng. Hãy mở ứng dụng và dừng kết nối trong PC Client.",
                }.get(stream.status_code, "Hãy xem thử đường dẫn /video trên PC.")
                raise DroidCamError(f"DroidCam trả về HTTP {stream.status_code}. {help_text}")
            if "text/html" in stream.headers.get("content-type", "").lower():
                raise DroidCamError("Điện thoại trả về trang web thay vì luồng hình. Kiểm tra đường dẫn /video trên PC.")
            buffer = bytearray()
            deadline = time.monotonic() + 8
            offset = 0
            for chunk in stream.iter_bytes():
                if time.monotonic() > deadline:
                    break
                buffer.extend(chunk)
                while len(buffer) >= 2:
                    start = buffer.find(b"\xff\xd8")
                    if start < 0:
                        del buffer[:-1]
                        break
                    if start:
                        del buffer[:start]
                    end = buffer.find(b"\xff\xd9", max(2, offset))
                    frame_size = len(buffer) if end < 0 else end + 2
                    if frame_size > 4 * 1024 * 1024:
                        raise DroidCamError("Khung hình DroidCam quá lớn. Hãy giảm độ phân giải trên điện thoại.")
                    if end < 0:
                        offset = len(buffer) - 1
                        break
                    frame = cv2.imdecode(np.frombuffer(buffer[:end + 2], dtype=np.uint8), cv2.IMREAD_COLOR)
                    del buffer[:end + 2]
                    offset = 0
                    if frame is not None:
                        yield frame
                        deadline = time.monotonic() + 8
        raise DroidCamError("Luồng /video không trả thêm khung JPEG. Đóng cửa sổ xem thử và dừng kết nối PC Client, rồi bật lại camera.")
    except httpx.TimeoutException:
        raise DroidCamError("DroidCam không phản hồi kịp. Kiểm tra IP, port và thử luồng hình trên PC.") from None
    except httpx.HTTPError:
        raise DroidCamError("Máy chạy AI không kết nối được tới điện thoại. Kiểm tra Wi-Fi IP, port và luồng hình trên PC.") from None


def browser_preview(source: Path, destination: Path) -> None:
    """Convert the model's mp4v output to VP8 for browsers without mp4v decoding."""
    capture = cv2.VideoCapture(str(source))
    writer = None
    try:
        width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH))
        height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
        if not width or not height:
            return
        scale = min(1, 800 / max(width, height))
        size = (max(2, int(width * scale) // 2 * 2), max(2, int(height * scale) // 2 * 2))
        writer = cv2.VideoWriter(str(destination), cv2.VideoWriter_fourcc(*"VP80"),
                                 capture.get(cv2.CAP_PROP_FPS) or 20, size)
        if not writer.isOpened():
            return
        while True:
            ok, frame = capture.read()
            if not ok:
                break
            writer.write(cv2.resize(frame, size))
    finally:
        if writer is not None:
            writer.release()
        capture.release()


def infer_upload(source: Path, output: Path, profile: str) -> dict:
    selected = detect_video_profile(source) if profile == "auto" else profile
    settings = load_config(ROOT / "configs" / ("urfd_demo.yaml" if selected == "urfd" else "mvp.yaml"))
    pipeline = build_pipeline(settings)
    evidence = VideoEvidence()
    try:
        result = pipeline.run_video(source, output_video=output, target_fps=settings.data.target_fps,
                                    crop_right_half=selected == "urfd", max_duration_seconds=120,
                                    on_prediction=evidence.capture)
    finally:
        pipeline.pose_estimator.close()
    preview = output.with_suffix(".webm")
    if output.is_file():
        try:
            browser_preview(output, preview)
        except (cv2.error, ValueError, OSError):
            preview.unlink(missing_ok=True)
    assessment = video_assessment(result)
    return {**assessment, "evidence": evidence.records(assessment["outcome"]), "profile": selected,
            "frames": result.frame_count, "sampled_frames": result.sampled_frame_count,
            "pose_frames": result.pose_frame_count, "predictions": result.prediction_count, "bounded": result.bounded}


def process_upload(source: Path, output: Path, profile: str) -> dict:
    if os.name != "nt":
        return infer_upload(source, output, profile)
    # A native MediaPipe teardown failure must not terminate the private HTTP service.
    report = output.with_suffix(".json")
    try:
        worker = subprocess.run(
            [sys.executable, str(Path(__file__).resolve()), "--analyze-upload", str(source), str(output), profile],
            timeout=165, creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if report.is_file():  # Published atomically only after inference and video encoding completed.
            return json.loads(report.read_text(encoding="utf-8"))
        if worker.returncode == 2:
            raise ValueError("Unsupported video")
        raise RuntimeError("FallGuard video worker failed")
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("FallGuard video worker timed out") from exc
    finally:
        report.unlink(missing_ok=True)
        report.with_suffix(".partial").unlink(missing_ok=True)


def create_app(key: str, backend_port: int = 8000, *, backend_host: str = "127.0.0.1") -> FastAPI:
    if len(key) < 32:
        raise RuntimeError("Run the private AI service via the HealthGuard launcher")
    lock = threading.Lock()
    cameras: dict[uuid.UUID, dict] = {}
    video_busy = False

    def forward_fall(spec: CameraStart, event_id: str, snapshot: str) -> None:
        for attempt in range(2):
            try:
                response = httpx.post(
                    f"http://{backend_host}:{backend_port}/api/v1/fallguard/internal/events",
                    headers={"X-FallGuard-Key": key},
                    json={"elder_id": str(spec.elder_id), "user_id": str(spec.user_id), "event_id": event_id, "notify": spec.notify, "snapshot": snapshot,
                          **({"camera_name": spec.camera_name} if spec.camera_name != "Camera" else {})},
                    timeout=20, trust_env=False,
                )
                if response.is_success:
                    return
                if response.status_code < 500:
                    break
            except httpx.HTTPError:
                pass
            if attempt == 0:
                time.sleep(1)
        print("FallGuard: không chuyển được sự kiện camera sang HealthGuard.", flush=True)

    def run_camera(spec: CameraStart, session_id: uuid.UUID, camera: dict):
        capture = pipeline = phone = None
        failure = None
        handled = set()
        try:
            settings = load_config(ROOT / "configs/mvp.yaml")
            with lock:
                if camera.get("stop") or time.monotonic() > camera["deadline"]:
                    return
            if spec.phone_ip:
                phone = phone_frames(spec.source)
                first_frame = next(phone)
                first_preview = jpeg_snapshot(first_frame)
                with lock:
                    if camera.get("stop") or time.monotonic() > camera["deadline"]:
                        return
                    camera["jpeg"] = first_preview
            else:
                capture = cv2.VideoCapture(spec.index)
                if not capture.isOpened():
                    failure = "Không mở được camera. Kiểm tra số camera và đóng ứng dụng khác đang dùng camera."
                    return
                capture.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
                capture.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
                capture.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            pipeline = build_pipeline(settings)
            period = 1 / settings.data.target_fps
            started = time.monotonic()
            next_frame = started
            next_preview = started
            frame_index = 0
            while True:
                with lock:
                    if camera.get("stop") or time.monotonic() > camera["deadline"]:
                        break
                now = time.monotonic()
                if now < next_frame:
                    time.sleep(min(next_frame - now, .05))
                    continue
                if phone is not None:
                    frame = first_frame if frame_index == 0 else next(phone)
                else:
                    ok, frame = capture.read()
                    if not ok:
                        failure = "Camera ngừng trả hình."
                        break
                now = time.monotonic()
                next_frame = max(next_frame + period, now)
                result = pipeline.process_frame(frame, frame_index, int((now - started) * 1000))
                frame_index += 1
                event = result.event
                if event and event.event_id and event.metadata.get("just_confirmed") and event.event_id not in handled:
                    handled.add(event.event_id)
                    executor.submit(forward_fall, spec, event.event_id, jpeg_snapshot(frame))
                if now < next_preview:
                    continue
                next_preview = now + .12
                canvas = pipeline.annotate_frame(frame, result, draw_status=False)
                height, width = canvas.shape[:2]
                if width > 800:
                    canvas = cv2.resize(canvas, (800, max(1, int(height * 800 / width))))
                ok, jpeg = cv2.imencode(".jpg", canvas, [cv2.IMWRITE_JPEG_QUALITY, 73])
                if ok:
                    state = pipeline.latest_event
                    prediction = pipeline.latest_prediction
                    with lock:
                        if not camera.get("stop"):
                            camera.update(
                                status="running", jpeg=base64.b64encode(jpeg).decode("ascii"),
                                state=state.state.value if state else "WARMING_UP",
                                posture=prediction.posture.name if prediction else None,
                                probability=prediction.fall_probability if prediction else None,
                            )
        except DroidCamError as exc:
            failure = str(exc)
        except Exception:
            failure = "Không khởi tạo hoặc xử lý được camera AI. Kiểm tra model và môi trường AI."
        finally:
            if phone is not None:
                phone.close()
            if capture is not None:
                capture.release()
            try:
                if pipeline is not None:
                    pipeline.pose_estimator.close()
            finally:
                with lock:
                    if camera.get("session_id") == session_id:
                        camera.update(status="failed" if failure else "stopped", error=failure, jpeg=None, running=False)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        with tempfile.TemporaryDirectory(prefix="healthguard-fallguard-") as folder:
            app.state.folder = Path(folder)
            yield
            with lock:
                for camera in cameras.values():
                    camera["stop"] = True
            executor.shutdown(wait=False, cancel_futures=True)

    api = FastAPI(lifespan=lifespan, docs_url=None, openapi_url=None, redoc_url=None)
    executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="healthguard-alert")

    @api.middleware("http")
    async def private_only(request: Request, call_next):
        if not hmac.compare_digest(request.headers.get("X-FallGuard-Key", "").encode(), key.encode()):
            return JSONResponse(status_code=403, content={"detail": "Private AI service"})
        return await call_next(request)

    @api.get("/health")
    def health():
        return {"ready": CHECKPOINT.is_file() and POSE.is_file(), "max_cameras": MAX_CAMERAS}

    @api.post("/camera/start")
    def start_camera(spec: CameraStart):
        with lock:
            active = [camera for camera in cameras.values() if camera.get("running")]
            if video_busy or len(active) >= MAX_CAMERAS:
                raise HTTPException(409, "Đã đủ 4 camera hoặc AI đang phân tích video.")
            if any(camera["spec"].source == spec.source for camera in active):
                raise HTTPException(409, "Nguồn camera này đã được mở ở một khung khác.")
            # Keep stopped session handles bounded without removing live sessions.
            for old_id in list(cameras):
                if len(cameras) < 32:
                    break
                if not cameras[old_id].get("running"):
                    del cameras[old_id]
            session_id = uuid.uuid4()
            camera = dict(
                session_id=session_id, spec=spec, running=True, status="starting",
                deadline=time.monotonic() + LEASE_SECONDS, jpeg=None, error=None, state="WARMING_UP",
            )
            cameras[session_id] = camera
            try:
                threading.Thread(target=run_camera, args=(spec, session_id, camera), daemon=True, name=f"healthguard-camera-{session_id}").start()
            except RuntimeError:
                del cameras[session_id]
                raise HTTPException(503, "Không khởi động được camera AI.") from None
        return {"session_id": session_id}

    @api.post("/camera/status")
    @api.post("/camera/stop")
    def camera_access(access: CameraAccess, request: Request):
        with lock:
            camera = cameras.get(access.session_id, {})
            spec = camera.get("spec")
            if not spec or camera["session_id"] != access.session_id or spec.user_id != access.user_id or spec.elder_id != access.elder_id:
                raise HTTPException(404, "Phiên camera không còn hoạt động.")
            if request.url.path.endswith("/stop"):
                camera.update(stop=True, status="stopped", jpeg=None)
            elif camera["running"] and not camera.get("stop"):
                camera["deadline"] = time.monotonic() + LEASE_SECONDS
            return {key: camera.get(key) for key in ("status", "jpeg", "error", "state", "posture", "probability")}

    @api.post("/video")
    async def analyze_video(request: Request, suffix: str, profile: Literal["normal", "urfd", "auto"] = "normal"):
        nonlocal video_busy
        if suffix not in VIDEO_SUFFIXES:
            raise HTTPException(415, "Định dạng video không được hỗ trợ.")
        with lock:
            if video_busy or any(camera.get("running") for camera in cameras.values()):
                raise HTTPException(409, "Tắt camera hoặc chờ video trước xử lý xong.")
            video_busy = True
        folder = request.app.state.folder
        result_id = uuid.uuid4()
        output = folder / f"{result_id}.mp4"
        preview = folder / f"{result_id}.webm"
        source = folder / f"{result_id}.upload{suffix}"
        completed = False

        try:
            # Result files are temporary and expire after an hour.
            for old in folder.iterdir():
                if old.stat().st_mtime < time.time() - 3600:
                    old.unlink(missing_ok=True)
            if sum(f.stat().st_size for f in folder.iterdir()) > 512 * 1024 * 1024:
                raise HTTPException(503, "Bộ nhớ video tạm đã đầy. Khởi động lại HealthGuard.")
            size = 0
            with source.open("wb") as handle:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > MAX_BYTES:
                        raise HTTPException(413, "Video tối đa 50 MB.")
                    handle.write(chunk)
            if not size:
                raise HTTPException(422, "Video trống.")
            result = await run_in_threadpool(process_upload, source, output, profile)
            completed = True
            return {**result, "result_id": str(result_id) if output.is_file() else None}
        except ValueError:
            raise HTTPException(422, "Không đọc được video hoặc clip dài quá 120 giây.") from None
        except (RuntimeError, OSError, cv2.error):
            raise HTTPException(503, "AI không phân tích được video. Kiểm tra model và môi trường AI.") from None
        finally:
            try:
                source.unlink(missing_ok=True)
                if not completed:
                    output.unlink(missing_ok=True)
                    preview.unlink(missing_ok=True)
            finally:
                with lock:
                    video_busy = False

    @api.get("/video/{result_id}")
    def video(result_id: uuid.UUID, request: Request):
        file = request.app.state.folder / f"{result_id}.webm"
        mime = "video/webm"
        if not file.is_file() or file.stat().st_size < 1024:
            file = request.app.state.folder / f"{result_id}.mp4"
            mime = "video/mp4"
        if not file.is_file() or file.stat().st_mtime < time.time() - 3600:
            raise HTTPException(404, "Video kết quả đã hết hạn.")
        return FileResponse(file, media_type=mime)

    return api


if __name__ == "__main__":
    if sys.argv[1:2] == ["--analyze-upload"]:
        source, output = Path(sys.argv[2]), Path(sys.argv[3])
        try:
            data = infer_upload(source, output, sys.argv[4])
        except ValueError:
            raise SystemExit(2) from None
        partial = output.with_suffix(".partial")
        partial.write_text(json.dumps(data), encoding="utf-8")
        partial.replace(output.with_suffix(".json"))
        raise SystemExit(0)
    app = create_app(
        os.environ.get("FALLGUARD_SERVICE_KEY", ""),
        int(os.getenv("FALLGUARD_BACKEND_PORT", "8000")),
        backend_host=os.getenv("FALLGUARD_BACKEND_HOST", "127.0.0.1"),
    )
    uvicorn.run(
        app,
        host=os.getenv("FALLGUARD_LISTEN_HOST", "127.0.0.1"),
        port=int(os.getenv("FALLGUARD_SERVICE_PORT", "8001")),
        access_log=False,
    )
