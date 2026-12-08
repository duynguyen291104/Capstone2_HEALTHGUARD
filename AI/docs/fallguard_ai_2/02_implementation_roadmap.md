# FallGuard AI 2.0 — Lộ Trình Triển Khai

> Tài liệu này là kế hoạch thực hiện cho 5 nâng cấp AI.
> Mỗi phase độc lập với nhau. Phase 1 có ưu tiên cao nhất.

---

## Phase 1 — Context-Aware Activity Recognition (ƯU TIÊN CAO NHẤT)

**Vấn đề:** Model hiện tại chỉ học 3 tư thế (UPRIGHT/TRANSITION/LYING). Không thể phân biệt ngã với ngồi xuống, gập người, quỳ, hay nằm nghỉ có chủ ý.

**Giải pháp:** Thêm activity head vào model — phân loại 6 hoạt động:
- `STANDING` — đứng bình thường  
- `WALKING` — đi bộ  
- `SITTING` — ngồi xuống có chủ ý  
- `BENDING` — gập người/cúi  
- `FALLING` — đang ngã  
- `LYING_STILL` — nằm sau ngã/nghỉ  

**Nguồn nhãn:** Pseudo-labels từ URFD bằng logic heuristic dựa trên:
- Nhãn sequence (fall/adl) + posture label frame đó
- Velocity và geometric features đã tính
- Không cần dữ liệu mới — tận dụng data đã có

### Các Thay Đổi Mã

| File | Thay đổi |
|---|---|
| `domain/enums.py` | Thêm `ActivityLabel` IntEnum |
| `domain/types.py` | Thêm `activity`, `activity_probabilities` vào `Prediction` |
| `config.py` | Thêm `num_activity_classes: int = 0` vào `ModelConfig` |
| `models/temporal.py` | Thêm optional `activity_head` khi `num_activity_classes > 0` |
| `models/temporal.py` | `TemporalOutput` thêm `activity_logits: Tensor | None` |
| `training/losses.py` | `MultiTaskLoss` thêm masked activity CE loss |
| `training/data.py` | `WindowDataset` thêm `activity_labels` (có thể None/-100) |
| `data/urfd.py` | Thêm `derive_activity_labels()` heuristic |
| `models/predictor.py` | `TemporalPredictor.predict()` trả về activity khi head có mặt |
| `inference/classifier.py` | `TorchTemporalClassifier.predict()` xử lý activity_logits |
| `api/schemas.py` | Thêm `activity`, `activity_probabilities` vào response |
| `tests/` | `tests/test_activity_head.py` — unit + integration tests |

### Backward Compatibility
- `num_activity_classes=0` → model giống hệt trước, checkpoint cũ tương thích
- `Prediction` thêm fields có giá trị default → không break code hiện tại
- API response thêm optional fields → không break client hiện tại

---

## Phase 2 — Early Fall Detection

**Vấn đề:** Model chỉ phân loại ở cuối mỗi 40-frame window. Phát hiện bị trễ ~2 giây.

**Giải pháp:** Online inference với variable-length causality. Model học predict từ window ngắn hơn.

### Chiến Lược
1. **Partial-window inference**: Accept window ngắn hơn `window_size` bằng cách padding hoặc packing
2. **Eager threshold**: Ngưỡng phát hiện thấp hơn khi confidence cao sớm
3. **Velocity amplification**: Weight features velocity nặng hơn khi phát hiện sớm

### Các Thay Đổi Mã

| File | Thay đổi |
|---|---|
| `inference/buffer.py` | `CausalSequenceBuffer.available()` cho partial windows |
| `inference/pipeline.py` | `process_pose()` trigger sớm khi buffer partial |
| `models/temporal.py` | Thêm `lengths` support đầy đủ cho RecurrentEncoder |
| `config.py` | `EventDetectionConfig` thêm `early_detection_min_frames` |
| `training/data.py` | Data augmentation: random window truncation |

---

## Phase 3 — Explainable AI (XAI)

**Vấn đề:** Không có giải thích nào cho quyết định. Khó debug false alarms.

**Giải pháp:** Gradient-based attribution để highlight joints và time steps quan trọng.

### Chiến Lược
1. **GradCAM-lite**: `∂event_logit/∂feature` để highlight features quan trọng nhất
2. **Joint importance**: Aggregate gradient qua 33 joints → joint saliency map
3. **Temporal importance**: Aggregate gradient qua 40 frames → frame importance
4. **Evidence string**: Tự động generate text explanation tiếng Việt

### Các Thay Đổi Mã

| File | Thay đổi |
|---|---|
| `models/predictor.py` | Thêm `explain()` method với gradient computation |
| `domain/types.py` | `Prediction` thêm `saliency: dict | None` |
| `inference/classifier.py` | `TorchTemporalClassifier.explain()` |
| `inference/pipeline.py` | `process_pose()` trả về saliency khi `explain=True` |
| `api/schemas.py` | `SkeletonPredictResponse` thêm `saliency` optional |
| `web/` | Dashboard hiển thị joint importance |

---

## Phase 4 — Uncertainty-Aware & Pose-Quality-Aware Inference

**Vấn đề:** Confidence = `max(posture_probabilities)` không tách biệt uncertainty với quality.

**Giải pháp:** Monte Carlo Dropout + Pose Quality Score.

### Chiến Lược
1. **MC Dropout**: Chạy model N lần với dropout active → mean + variance
2. **Pose Quality Score (PQS)**: Tỷ lệ joints valid + visibility median
3. **Composite Confidence**: `confidence = model_prob × (1 - uncertainty) × pqs`
4. **Low-PQS Alert**: Từ chối hoặc flag quyết định khi PQS thấp

### Các Thay Đổi Mã

| File | Thay đổi |
|---|---|
| `models/predictor.py` | `predict_with_uncertainty(n_samples=10)` với MC Dropout |
| `domain/types.py` | `Prediction` thêm `uncertainty`, `pose_quality` fields |
| `features/preprocessing.py` | `compute_pose_quality()` → PQS float |
| `inference/pipeline.py` | Integrate PQS vào prediction pipeline |
| `config.py` | Thêm `mc_dropout_samples`, `min_pose_quality` |
| `api/schemas.py` | Response thêm `uncertainty`, `pose_quality` |

---

## Phase 5 — Multi-Person Detection & Tracking

**Vấn đề:** Pipeline chỉ xử lý 1 người. Môi trường thực có nhiều người.

**Giải pháp:** Person tracking với SORT/ByteTrack + per-person buffer/state machine.

### Chiến Lược
1. **Detection**: MediaPipe multi-person mode hoặc bounding box từ full-frame
2. **Tracking**: Simple IoU-based tracking (không cần thư viện ngoài)
3. **Per-Person State**: `Dict[person_id, InferencePipeline]` với timeout cleanup
4. **Alert Deduplication**: Không gửi nhiều alert cho cùng 1 người

### Các Thay Đổi Mã

| File | Thay đổi |
|---|---|
| `inference/pipeline.py` | `MultiPersonPipeline` wrapping Dict của `InferencePipeline` |
| `inference/tracker.py` | IoU-based bounding box tracker (file mới) |
| `pose/mediapipe_estimator.py` | Multi-person inference mode |
| `domain/types.py` | `Prediction` đã có `person_id` field |
| `api/schemas.py` | `SkeletonPredictRequest.person_id` đã có |
| `api/main.py` | Stateful per-person sessions qua `person_id` |

---

## Thứ Tự Ưu Tiên

```
Phase 1 (P1) ─── Context-Aware Activity Recognition  ← BẮT ĐẦU NGAY
Phase 2 (P2) ─── Early Fall Detection               (sau P1)
Phase 3 (P3) ─── Explainable AI                     (có thể song song P2)
Phase 4 (P4) ─── Uncertainty-Aware Inference        (sau P3)
Phase 5 (P5) ─── Multi-Person Detection             (sau P1, P2)
```

---

## Nguyên Tắc Triển Khai

1. **Backward compatibility**: Checkpoint cũ vẫn load được
2. **No invented numbers**: Không bịa metric — chạy test thật
3. **Test-first**: Mỗi feature có test trước khi deploy
4. **Causal-only**: Không dùng future frames trong inference
5. **Không cần data mới cho P1**: Tận dụng URFD đã có
6. **Vietnamese docs**: Mỗi phase có file giải thích lý thuyết tiếng Việt

---

## Định Nghĩa Hoàn Thành (Definition of Done)

### Phase 1 Done khi:
- [ ] `ActivityLabel` enum tồn tại trong `domain/enums.py`
- [ ] `Prediction` có `activity`, `activity_probabilities` fields
- [ ] `MultiTaskTemporalModel` build được với `num_activity_classes=6`
- [ ] `MultiTaskLoss` tính activity loss với ignore_index=-100
- [ ] `derive_activity_labels()` sinh pseudo-labels cho URFD
- [ ] `TorchTemporalClassifier.predict()` trả về activity
- [ ] API response bao gồm activity fields
- [ ] `tests/test_activity_head.py` pass 100%
- [ ] Checkpoint cũ vẫn load và predict bình thường
- [ ] `docs/fallguard_ai_2/03_ai_theory_vi.md` được viết

### Mỗi Phase tiếp theo Done khi:
- [ ] Tests pass
- [ ] Backward compat giữ nguyên
- [ ] Vietnamese doc được viết
- [ ] Không có invented metrics
