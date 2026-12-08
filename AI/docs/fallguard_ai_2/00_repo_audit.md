# FallGuard AI 2.0 — Kiểm Toán Kho Mã Nguồn

> Audit thực hiện 2026-11-02 trước khi bắt đầu bất kỳ thay đổi nào.
> Mỗi mục trong tài liệu này được xác minh bằng cách đọc mã nguồn thực tế.

---

## 1. Tổng Quan Stack

| Thành phần | Phiên bản / Chi tiết |
|---|---|
| Python | 3.12 (được khóa trong bootstrap) |
| Deep Learning | PyTorch ≥ 2.5, CUDA 12.8 trên Windows |
| Pose Estimation | MediaPipe Tasks 0.10.x, mô hình `pose_landmarker_full.task` và `_lite.task` |
| Web Framework | FastAPI ≥ 0.115 + Uvicorn |
| Database | SQLite (WAL mode) — `runtime/fallguard.db` |
| CLI | Typer + Rich |
| Package Manager | uv (tự chứa trong `.tools/`) |
| Frontend | Vanilla JS/CSS — không có build step |
| Config | Pydantic v2 `AppConfig` với 8 mô hình lồng nhau |
| Linting | Ruff |
| Testing | pytest + pytest-cov |

---

## 2. Cấu Trúc Thư Mục

```
src/fallguard/
├── cli.py                        # Typer app — mọi lệnh CLI
├── config.py                     # AppConfig, 8 Pydantic v2 models
├── domain/
│   ├── enums.py                  # PostureLabel, SystemState, RiskLevel
│   └── types.py                  # PoseFrame, Prediction, EventUpdate, SequenceRecord
├── data/
│   ├── urfd.py                   # Downloader, parser CSV, derive_annotations()
│   ├── download.py               # HTTP resume, ZIP, retry
│   ├── manifest.py               # SequenceManifest I/O
│   └── synthetic.py              # Dữ liệu tổng hợp cho smoke test
├── pose/
│   ├── mediapipe_estimator.py    # MediaPipe Tasks wrapper
│   └── prepare.py                # Resumable pipeline: video → pose NPZ
├── features/
│   ├── preprocessing.py          # Normalize, interpolate, build_frame_features() → 239 feats
│   └── windows.py                # build_causal_windows() → CausalWindowBatch
├── models/
│   ├── temporal.py               # MultiTaskTemporalModel, GRU/LSTM/TCN encoders
│   ├── predictor.py              # TemporalPredictor, load_predictor()
│   ├── classifier.py             # TemporalClassifier protocol, DummyClassifier, TorchTemporalClassifier
│   └── rule.py                   # PoseRuleBaseline
├── training/
│   ├── data.py                   # WindowDataset, load_window_dataset()
│   ├── losses.py                 # MultiTaskLoss (CE + BCE-with-logits)
│   ├── trainer.py                # train_model(), Trainer.fit(), early stopping
│   ├── metrics.py                # Posture/event metrics
│   ├── evaluate.py               # evaluate_checkpoint()
│   └── calibration.py            # calibrate_event_threshold()
├── inference/
│   ├── buffer.py                 # CausalSequenceBuffer (deque, stride-aware)
│   ├── classifier.py             # TemporalClassifier protocol + adapters
│   ├── pipeline.py               # InferencePipeline, run_video(), annotate_frame()
│   └── state_machine.py          # FallStateMachine (EMA, inactivity)
├── api/
│   ├── main.py                   # FastAPI factory, tất cả endpoints (674 dòng)
│   ├── schemas.py                # Pydantic v2 request/response models
│   ├── store.py                  # SQLiteEventStore
│   └── webhook.py                # HMAC-SHA256 webhook
├── notifications/
│   └── telegram.py               # TelegramNotifier (text + photo)
└── web/                          # Dashboard HTML/CSS/JS không build
```

---

## 3. Pipeline Dữ Liệu End-to-End

```
URFD video/ảnh PNG
    → MediaPipe Tasks (33 landmarks × [x,y,z,visibility])
    → interpolate_short_gaps() — nội suy gap ≤ max_gap khớp
    → normalize_landmarks() — hip-center + torso-scale
    → build_frame_features() → 239 features/frame:
        • 33 joints × 3 xyz           = 99
        • 33 visibility flags          = 33
        • 33 joints × 3 velocity       = 99
        • 8 geometric features         = 8
    → build_causal_windows() — 40-frame causal sliding windows, stride=5
    → WindowDataset (features [N,40,239], posture_labels, event_labels)
    → MultiTaskTemporalModel (GRU/LSTM/TCN encoder)
        ├── posture_head → 3-class softmax (UPRIGHT/TRANSITION/LYING)
        └── event_head → sigmoid (xác suất fall)
    → FallStateMachine (EMA smoothing, state transitions)
    → FastAPI + SQLiteEventStore + Telegram/webhook
```

---

## 4. Mô Hình Hiện Tại

| Thông số | Giá trị |
|---|---|
| Kiến trúc | GRU 2 lớp, hidden=96 |
| Input | 239 features/frame, 40 frames/window |
| Tham số | 153,316 |
| Model version | `gru-20260723T150809Z` |
| Best epoch | 9 (early stop tại epoch 16) |
| Threshold | 0.86 (calibrate trên validation) |
| event_positive_weight | 8.81 (mất cân bằng lớp nghiêm trọng) |
| device | cuda |

### Kết Quả Test (cross-sequence, URFD preview)

| Metric | Giá trị |
|---|---|
| Posture accuracy | 0.840 |
| Posture macro F1 | 0.615 |
| Frame event precision | 0.429 |
| Frame event recall | 1.000 |
| Frame event F1 | 0.600 |
| Event-level precision | 0.600 |
| Event-level recall | 1.000 |
| Event-level F1 | 0.750 |
| False alarms/video | 0.222 |

*Lưu ý: Split nhỏ (156 test windows, 9 sequence), không thể diễn giải thành hiệu năng lâm sàng.*

---

## 5. Đặc Tả Nhãn Dữ Liệu

### 5.1 Nguồn Nhãn URFD
- URFD cung cấp nhãn tư thế qua 2 file CSV: `urfall-cam0-falls.csv` và `urfall-cam0-adls.csv`
- Nhãn gốc: `-1` (UPRIGHT), `0` (TRANSITION), `1` (LYING)
- Ánh xạ trong `map_posture_labels()`: `-1→0`, `0→1`, `1→2`

### 5.2 Dẫn Xuất Nhãn Sự Kiện
- `derive_annotations()` trong `data/urfd.py`:
  - Fall sequence: event=1 từ frame TRANSITION đầu tiên đến `impact + post_impact_hold_frames=20`
  - ADL sequence: event=0 tuyệt đối kể cả khi nằm xuống (deliberate)
- Điều này ngăn leakage: nằm xuống trong ADL không bao giờ là positive event

### 5.3 Ký Hiệu Bỏ Qua
- `IGNORE_LABEL = -100` cho frame không có nhãn tư thế hợp lệ trong URFD CSV
- Các window kết thúc tại frame `IGNORE_LABEL` bị loại khỏi dataset

---

## 6. API Endpoints

| Method | Path | Mô tả |
|---|---|---|
| GET | `/` | Dashboard HTML |
| GET | `/health` | Kiểm tra sức khỏe dịch vụ |
| GET | `/v1/model` | Thông tin mô hình đang chạy |
| POST | `/v1/predict/skeleton` | Phân loại từ skeleton sequence |
| POST | `/v1/predict/video` | Upload video → inference |
| GET | `/v1/events` | Danh sách sự kiện ngã |
| GET | `/v1/events/{event_id}` | Chi tiết sự kiện |
| POST | `/v1/events/{event_id}/feedback` | Phản hồi {true_fall, false_alarm, uncertain} |
| GET | `/v1/metrics/summary` | Tóm tắt metrics |

---

## 7. Database Schema

Bảng `events` (SQLite, WAL mode):

```sql
CREATE TABLE events (
    event_id     TEXT PRIMARY KEY,
    camera_id    TEXT,
    state        TEXT,          -- SystemState enum
    risk_level   TEXT,
    timestamp_ms INTEGER,
    inactive_seconds REAL,
    self_recovery    INTEGER,   -- bool
    evidence_json    TEXT,      -- JSON array
    metadata_json    TEXT,      -- JSON object
    feedback_label   TEXT,      -- true_fall | false_alarm | uncertain
    created_at   TEXT,
    updated_at   TEXT
)
```

UPSERT bằng `ON CONFLICT(event_id) DO UPDATE SET` — an toàn cho concurrent writes.

---

## 8. Config System

`AppConfig` (Pydantic v2, `config.py`):

```
AppConfig
├── project: ProjectConfig       — tên, phiên bản, seed
├── paths: PathConfig            — data_dir, artifacts_dir, runtime_dir
├── split: SplitConfig           — train/val/test ratio, stratify
├── data: DataConfig             — window_size=40, stride=5, fps=20
├── features: FeatureConfig      — include_xyz/visibility/velocity/geometry
├── model: ModelConfig           — architecture=gru, hidden_size=96, num_layers=2
├── training: TrainingConfig     — epochs, batch_size, lr, early_stopping
├── event_detection: EventDetectionConfig — threshold, EMA, state times
└── api: ApiConfig               — host, port, workers
```

---

## 9. Bugs Đã Xác Định

| ID | File | Dòng | Mô tả | Mức độ |
|---|---|---|---|---|
| B1 | `inference/state_machine.py` | ~137 | `assert self._possible_since_ms is not None` — bị bỏ qua khi chạy với `-O` | MEDIUM |
| B2 | `api/main.py` | ~674 | `app = create_app()` ở module level — side effect khi import | LOW |
| B3 | `api/main.py` | POST `/v1/predict/skeleton` | Tạo `InferencePipeline` + `FallStateMachine` mới mỗi request — không có state liên tục | HIGH |
| B4 | `training/trainer.py` | `set_deterministic()` | `warn_only=True` — metadata tuyên bố determinism nhưng không đảm bảo | LOW |
| B5 | `inference/pipeline.py` | `run_video()` | File output bị mồ côi nếu video processing thất bại giữa chừng | LOW |

---

## 10. Những Gì Còn Thiếu

### 10.1 AI/ML (Nội Dung Của FallGuard 2.0)
- **Không phân biệt ADL**: mô hình chỉ học 3 tư thế, không phân biệt ngồi/gập người/quỳ với ngã
- **Không Early Detection**: chưa có cơ chế phát hiện sớm
- **Không XAI**: không có giải thích nào cho quyết định
- **Không Uncertainty**: confidence chỉ là `max(posture_probabilities)`, không tách uncertainty
- **Không Multi-Person**: pipeline chỉ xử lý 1 người

### 10.2 Kỹ Thuật
- Không có Docker / container
- Không có CI/CD (GitHub Actions, etc.)
- Không có schema migrations cho SQLite
- `input_size` (239) không được validate tại inference time
- `weights_only=False` trong `torch.load` (security risk đã ghi nhận)

### 10.3 Dữ Liệu
- Chỉ URFD camera 0 preview
- Cross-sequence split (không phải cross-subject do thiếu mapping đáng tin)
- Không có UP-Fall, MobiAct, hoặc dataset thực tế khác

---

## 11. Giao Ước Hình Dạng Tensor

| Điểm | Shape | Ý Nghĩa |
|---|---|---|
| `PoseFrame.landmarks` | `(33, 4)` | `[x, y, z, visibility]` per joint |
| `PoseFrame.valid` | `(33,)` | bool mask per joint |
| Feature window | `(40, 239)` | `[time, features]` sau preprocessing |
| Model input | `(B, 40, 239)` | batch-first |
| `posture_logits` | `(B, 3)` | pre-softmax |
| `event_logits` | `(B,)` | pre-sigmoid |
| Checkpoint `model_spec` | dict | để reconstruct model |

---

## 12. Vấn Đề Bảo Mật

1. **`.env`** chứa Telegram token thật — đã gitignore, user cần revoke nếu từng share
2. `torch.load(..., weights_only=False)` — pickle deserialization, rủi ro nếu checkpoint không tin cậy
3. `FALLGUARD_WEBHOOK_SECRET` được mã hóa HMAC-SHA256 — implementation đúng
4. Không có authentication trên API — production cần thêm
5. Upload file video chưa kiểm tra MIME type đúng cách (chỉ kiểm tra extension)

---

## 13. Audit Kết Luận

Codebase là một prototype nghiên cứu hoàn chỉnh và được tổ chức tốt:
- Pipeline từ đầu đến cuối hoạt động
- Test coverage tốt cho các thành phần core
- Config system linh hoạt và type-safe
- State machine đúng đắn về mặt logic
- Điểm yếu chính: model chỉ học tư thế, không phân biệt ngã với ADL có tư thế tương tự

FallGuard 2.0 sẽ giải quyết điểm yếu này thông qua 5 nâng cấp AI được mô tả trong `02_implementation_roadmap.md`.
