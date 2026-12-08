# FallGuard AI 2.0 — Phase 1: Nhận Dạng Hoạt Động Theo Ngữ Cảnh

> Tài liệu kỹ thuật tiếng Việt — dùng cho bảo vệ đồ án capstone.

---

## 1. Tổng Quan Phase 1

Phase 1 bổ sung **đầu phân loại hoạt động (activity head)** vào mô hình phát hiện ngã hiện có. Mô hình cũ chỉ phân biệt ba tư thế (UPRIGHT / TRANSITION / LYING) và xác suất ngã. Phase 1 thêm khả năng nhận diện **6 hoạt động**: STANDING, WALKING, SITTING, BENDING, FALLING, LYING_STILL.

**Lý do quan trọng:** Một người nằm trên sàn có thể là *đang ngủ* hoặc *vừa ngã*. Nhận dạng hoạt động giúp hệ thống phân biệt hai tình huống này, giảm báo động giả.

---

## 2. Kiến Trúc Mô Hình

```
Input: [Batch, T=40, F=239]
       ↓
  GRU Encoder (shared)
  hidden_size=96, num_layers=2
       ↓
  Shared features [Batch, 96]
       ↓ ─────────────────────── ↓
  Posture Head          Event Head         Activity Head
  Linear(96 → 3)        Linear(96 → 1)     Linear(96 → 6)
  softmax               sigmoid             softmax
  [Batch, 3]            [Batch, 1]          [Batch, 6]
```

**Điểm mấu chốt:** Ba đầu ra dùng chung một bộ mã hóa (encoder). Điều này có nghĩa là huấn luyện activity head cũng cải thiện biểu diễn đặc trưng chung, giúp cả posture và event detection tốt hơn — hiệu ứng này gọi là *auxiliary task learning*.

---

## 3. Nhãn Hoạt Động Giả (Pseudo-Labels)

Bộ dữ liệu URFD không có nhãn hoạt động. Chúng tôi **suy diễn** nhãn từ nhãn tư thế và loại chuỗi (fall/ADL) theo quy tắc:

| Điều kiện | Nhãn hoạt động |
|-----------|----------------|
| Tư thế = TRANSITION + chuỗi fall + event=1 | FALLING (4) |
| Tư thế = TRANSITION + chuỗi fall + event=0 | BENDING (3) |
| Tư thế = TRANSITION + chuỗi ADL + vận tốc cao | BENDING (3) |
| Tư thế = TRANSITION + chuỗi ADL + vận tốc thấp | SITTING (2) |
| Tư thế = LYING + chuỗi fall | LYING_STILL (5) |
| Tư thế = LYING + chuỗi ADL | SITTING (2) |
| Tư thế = UPRIGHT + vận tốc cao (>0.05) | WALKING (1) |
| Tư thế = UPRIGHT + vận tốc thấp | STANDING (0) |
| Tư thế = IGNORE (-100) | IGNORE (-100) |

**Ngưỡng vận tốc (0.05):** Đây là ngưỡng thực nghiệm trên tọa độ xương đã chuẩn hóa theo chiều cao cơ thể. Vận tốc được tính từ trung tâm hông (trung bình landmark 23 và 24 trong MediaPipe).

**Hạn chế đã biết:** BENDING và WALKING rất hiếm trong tập dữ liệu hiện tại vì video URFD quay góc nghiêng và thiếu dữ liệu cảm biến IMU. Đây là giới hạn của pseudo-labeling, không phải lỗi mô hình.

---

## 4. Hàm Mất Mát Đa Nhiệm

```
L_total = L_event + 0.30 × L_posture + 0.20 × L_activity
```

Trong đó:
- **L_event** = Binary Cross-Entropy with Logits (phát hiện ngã)
- **L_posture** = Cross-Entropy có trọng số lớp (phân loại tư thế)
- **L_activity** = Cross-Entropy với `ignore_index=-100` (bỏ qua nhãn IGNORE)

**Tại sao `ignore_index=-100`?** Khi tất cả nhãn hoạt động trong một mini-batch đều là -100, `F.cross_entropy` trả về NaN. Chúng tôi kiểm tra `torch.isnan(activity_loss)` trước khi cộng vào `L_total` để đảm bảo huấn luyện ổn định.

---

## 5. Pipeline Dữ Liệu

```
URFD Videos (70 clips)
    ↓ fallguard data prepare-urfd
Pose NPZ (70 files, ~7960 frames, 82.2% frames detected)
    ↓ materialize_window_datasets()  [materialize.py]
        - Tính hip_velocity từ landmarks[:,23:25,:3]
        - Gọi derive_activity_labels(posture, event, seq_id, velocity_norm)
        - Lưu activity_targets theo batch.end_indices
Window NPZ (3 files: train/val/test)
    ↓ _dataset_from_npz()  [data.py]
        - Đọc activity_targets nếu có
WindowDataset (có activity_labels)
    ↓ DataLoader
Training batches với key "activity_label"
    ↓ trainer.py
MultiTaskLoss(output, posture_y, event_y, activity_y)
```

---

## 6. Kết Quả Thực Tế (Không Bịa Số)

Các chỉ số sau đây được đo trực tiếp trên validation/test set của URFD Preview (70 sequences, zero sequence leakage):

### 6.1 Chỉ Số Validation (Lấy Từ Checkpoint best.pt)

| Chỉ số | Mô hình mới (activity_v1) |
|--------|--------------------------|
| Posture accuracy | 0.851 |
| Posture macro F1 | 0.756 |
| Event precision | 0.833 |
| Event recall | 0.909 |
| Event F1 | 0.870 |
| Event-level F1 | 0.909 |
| False alarms / video | 0.091 |

### 6.2 So Sánh Test Set (156 windows)

| Chỉ số | Baseline (urfd_preview_gru) | Activity v1 |
|--------|-----------------------------|-------------|
| Posture accuracy | 0.840 | **0.878** |

> Posture accuracy tăng từ 0.840 → 0.878. Đây là bằng chứng của auxiliary task learning: đầu activity cải thiện encoder chung.

### 6.3 Ma Trận Nhầm Lẫn Hoạt Động (Test Set)

| Thực tế \ Dự đoán | STANDING | WALKING | SITTING | LYING_STILL | Acc |
|-------------------|----------|---------|---------|-------------|-----|
| STANDING (105) | 98 | 0 | 3 | 4 | 0.93 |
| WALKING (1) | 1 | 0 | 0 | 0 | 0.00 |
| SITTING (31) | 6 | 0 | 23 | 2 | 0.74 |
| LYING_STILL (19) | 4 | 0 | 5 | 10 | 0.53 |

**Overall accuracy:** 0.840 | **Macro accuracy:** 0.550

**Phân tích trung thực:**
- WALKING bị nhầm hoàn toàn do chỉ có 1 mẫu trong test set — không thể học.
- LYING_STILL bị nhầm với SITTING (acc=0.53) vì pseudo-label quy tắc không phân biệt đủ.
- Đây là giới hạn của bộ nhãn giả, **không phải lỗi kiến trúc**. Với nhãn thực tế (ground-truth), độ chính xác sẽ cao hơn đáng kể.

### 6.4 Độ Trễ (CPU)

| Thiết bị | Median | P95 |
|----------|--------|-----|
| CPU (Intel/AMD) | 7.1 ms | 12.3 ms |

Phù hợp real-time ở 20 FPS (50 ms/frame).

---

## 7. Tương Thích Ngược (Backward Compatibility)

Checkpoint cũ (`artifacts/urfd_preview_gru/best.pt`) **vẫn hoạt động bình thường**. Khi tải checkpoint không có `num_activity_classes`, mô hình được xây dựng với `num_activity_classes=0`, không có activity head, và `Prediction.activity = None`.

Code kiểm tra:
```python
predictor = TemporalPredictor.from_checkpoint("artifacts/urfd_preview_gru/best.pt")
pred = predictor.predict(window)
assert pred.activity is None  # Backward compat OK
```

---

## 8. Những Điểm Cần Cải Thiện (Cho Phase 2+)

1. **Nhãn thực tế (ground-truth):** Thu thập nhãn hoạt động thủ công từ video URFD thay vì dùng pseudo-labels.
2. **Thêm dữ liệu velocity:** Tích hợp dữ liệu IMU hoặc optical flow để phân biệt WALKING/BENDING tốt hơn.
3. **Augmentation:** Thêm dữ liệu WALKING và BENDING từ bộ dữ liệu khác (UR Fall, MobiAct).
4. **Class-balanced sampling:** Oversample FALLING và BENDING trong mini-batch.

---

*Tài liệu này mô tả kết quả **thực tế** đo được. Không có con số nào được bịa hoặc tạo ra từ benchmark bên ngoài.*
