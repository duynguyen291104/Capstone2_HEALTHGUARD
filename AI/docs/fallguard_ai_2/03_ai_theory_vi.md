# FallGuard AI 2.0 — Lý Thuyết AI Phase 1: Nhận Dạng Hoạt Động Theo Ngữ Cảnh

> Tài liệu giảng dạy bằng tiếng Việt cho sinh viên capstone.
> Không chứa số liệu bịa đặt — tất cả con số là từ code thực tế.

---

## 1. Vấn Đề: Tại Sao Model Cũ Không Đủ?

Model FallGuard 1.0 chỉ học ba tư thế:

| Nhãn | Ý nghĩa | Vấn đề |
|---|---|---|
| `UPRIGHT` (0) | Đứng thẳng | Không phân biệt đứng với đi bộ |
| `TRANSITION` (1) | Đang chuyển tư thế | Không phân biệt ngã với ngồi xuống |
| `LYING` (2) | Nằm | Không phân biệt nằm sau ngã với nằm nghỉ |

**Hậu quả:** Khi người cao tuổi ngồi xuống ghế hoặc gập người lấy đồ, model thấy tư thế `TRANSITION → LYING` và phát sinh false alarm.

---

## 2. Giải Pháp: Multi-Task Learning Với Activity Head

Thay vì sửa state machine (fix triệu chứng), FallGuard 2.0 dạy model phân biệt **hoạt động** (activity):

```
Input: cửa sổ 40 frame skeleton
    ↓
[Shared GRU Encoder]
    ↓ hidden state
    ├─ posture_head → 3 lớp (UPRIGHT/TRANSITION/LYING)
    ├─ event_head   → 1 sigmoid (xác suất fall)
    └─ activity_head→ 6 lớp (STANDING/WALKING/SITTING/BENDING/FALLING/LYING_STILL)  ← MỚI
```

### 2.1 Sáu Lớp Hoạt Động

| Label | Giá trị | Mô tả |
|---|---|---|
| `STANDING` | 0 | Đứng yên |
| `WALKING` | 1 | Đi bộ — vận tốc cao, tư thế thẳng |
| `SITTING` | 2 | Ngồi xuống có chủ ý (ADL) |
| `BENDING` | 3 | Gập người cúi xuống (ADL) |
| `FALLING` | 4 | Đang ngã thực sự |
| `LYING_STILL` | 5 | Nằm sau khi ngã |

### 2.2 Tại Sao Dùng Shared Encoder?

Thay vì train hai model riêng biệt, chúng ta train một encoder chung:

- **Hiệu quả tính toán:** Một lần forward pass tính cả ba kết quả
- **Transfer learning nội bộ:** Posture và activity chia sẻ đặc trưng skeleton
- **Regularization:** Multi-task loss ngăn overfit vào một task

Đây là nguyên tắc **Multi-Task Learning (MTL)** — phổ biến trong NLP (BERT), vision (Mask R-CNN) và nhiều lĩnh vực khác.

---

## 3. Nhãn Giả (Pseudo-Labels)

URFD không có nhãn activity. Chúng ta **dẫn xuất** nhãn từ thông tin có sẵn.

### 3.1 Logic Heuristic

```python
def derive_activity_labels(posture_labels, event_labels, sequence_id, velocity_norm=None):
    is_fall = sequence_id.startswith("fall-")
    
    for each frame i:
        if posture[i] == TRANSITION:
            if is_fall AND event[i] == 1:
                activity[i] = FALLING          # ngã thực sự
            elif high_velocity:
                activity[i] = BENDING          # gập người nhanh (ADL)
            else:
                activity[i] = SITTING          # ngồi xuống chậm (ADL)
                
        elif posture[i] == LYING:
            if is_fall:
                activity[i] = LYING_STILL      # nằm sau ngã
            else:
                activity[i] = SITTING          # nằm có chủ ý (ADL)
                
        elif posture[i] == UPRIGHT:
            if high_velocity:
                activity[i] = WALKING
            else:
                activity[i] = STANDING
```

### 3.2 Hạn Chế Của Pseudo-Labels

Đây là nhãn gần đúng, không phải nhãn vàng:
- Không có cảm biến gia tốc để đo vận tốc chính xác
- Một số ADL giống ngã về mặt tư thế (quỳ, ngồi bệt xuống sàn)
- URFD không có annotation activity level

**Giải pháp:** Dùng `ignore_index=-100` cho frame không chắc chắn. PyTorch sẽ không tính gradient cho những frame này.

---

## 4. Loss Function Mở Rộng

### 4.1 Loss Cũ (FallGuard 1.0)

```
L_total = L_event + w_posture × L_posture
        = BCE(event) + 0.30 × CE(posture)
```

### 4.2 Loss Mới (FallGuard 2.0)

```
L_total = L_event + w_posture × L_posture + w_activity × L_activity
        = BCE(event) + 0.30 × CE(posture) + 0.20 × CE(activity, ignore=-100)
```

**Tại sao `ignore_index=-100`?**

PyTorch `cross_entropy(..., ignore_index=-100)` sẽ:
- Tính loss chỉ cho frame có nhãn hợp lệ (≥ 0)
- Bỏ qua frame được gán nhãn -100
- Không ảnh hưởng gradient của encoder cho frame không rõ

Đây là kỹ thuật chuẩn khi nhãn không đầy đủ (partially labelled data).

---

## 5. Backward Compatibility

FallGuard 2.0 thiết kế để checkpoint cũ vẫn chạy được:

| Trường hợp | Hành vi |
|---|---|
| Checkpoint cũ (không có `activity_head`) | Load bình thường, `activity=None` |
| `num_activity_classes=0` trong config | Model không tạo activity head |
| `Prediction.activity` mặc định | `None` — code cũ không bị break |
| API response | `detected_activity=None` — backward compatible |

Code kiểm tra:
```python
# models/temporal.py
self.activity_head = (
    nn.Linear(self.encoder.output_size, num_activity_classes)
    if num_activity_classes > 0
    else None
)
```

---

## 6. Ví Dụ Inference

### Model Không Có Activity Head (FallGuard 1.0)
```python
Prediction(
    posture=TRANSITION,
    posture_probabilities=(0.05, 0.88, 0.07),
    fall_probability=0.72,
    activity=None,                    # không có thông tin
    activity_probabilities=None
)
```

### Model Có Activity Head (FallGuard 2.0)
```python
Prediction(
    posture=TRANSITION,
    posture_probabilities=(0.05, 0.88, 0.07),
    fall_probability=0.72,
    activity=SITTING,                 # phân biệt: đây là ADL!
    activity_probabilities=(0.02, 0.01, 0.78, 0.15, 0.03, 0.01)
    #                       STAND WALK  SIT  BEND  FALL  LIE
)
```

State machine có thể dùng `activity=SITTING` để hạ ngưỡng xác nhận fall, giảm false alarm.

---

## 7. Kết Nối Với Phase Tiếp Theo

- **Phase 2 (Early Detection):** Activity head giúp phát hiện `BENDING→FALLING` transition sớm hơn
- **Phase 3 (XAI):** Gradient của activity logits highlight joints quan trọng cho từng hoạt động
- **Phase 4 (Uncertainty):** Activity distribution entropy đo độ chắc chắn của nhận dạng

---

## 8. Câu Hỏi Bảo Vệ Dự Kiến

**Q: Tại sao không dùng rule-based activity recognition thay vì học?**

A: Rule-based cứng nhắc với ngưỡng. Model học phân phối xác suất, robust hơn với noise và người có dáng đi khác nhau.

**Q: Pseudo-labels có gây bias không?**

A: Có — đây là hạn chế đã ghi nhận. Nhãn giả tốt hơn không có nhãn, nhưng kém hơn nhãn con người. Hướng cải thiện: thu thập annotation thực sự cho một subset, dùng semi-supervised learning.

**Q: Tại sao activity_loss_weight=0.20 nhỏ hơn posture_loss_weight=0.30?**

A: Activity dùng pseudo-labels (nhiễu), posture dùng nhãn URFD thật. Weight nhỏ hơn → gradient từ nhãn nhiễu ảnh hưởng ít hơn đến encoder chung.

**Q: Model có bao giờ dự đoán `FALLING` cho ADL sequence không?**

A: Trong lý thuyết không nên — heuristic gán nhãn đặt event_labels=0 cho toàn bộ ADL. Nhưng nếu pattern skeleton giống fall, model có thể nhầm. Đây là false positive — điều quan trọng là model nên học từ nhiều dữ liệu đa dạng hơn.
