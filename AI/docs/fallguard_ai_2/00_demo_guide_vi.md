# Hướng Dẫn Demo FallGuard AI 2.0

> Chạy demo end-to-end trên Windows, sử dụng checkpoint mới có activity head.

---

## Yêu Cầu

- Python 3.12, CUDA 12.8 (RTX 3050 hoặc bất kỳ GPU NVIDIA nào)
- Môi trường ảo đã được khởi tạo bằng `uv` (xem README)
- Checkpoint: `artifacts/urfd_activity_v1/best.pt`

---

## Bước 1: Kiểm Tra Môi Trường

```powershell
cd C:\Users\Admin\Downloads\C2.SE_Capston2

# Kiểm tra model đã train
.tools\uv\uv.exe run python -c "
from fallguard.models.predictor import TemporalPredictor
p = TemporalPredictor.from_checkpoint('artifacts/urfd_activity_v1/best.pt', device='cpu')
meta = p.metadata()
print('Model:', meta['architecture'], '| Activities:', meta['activity_classes'])
print('Input size:', meta['input_size'])
"
```

Kết quả mong đợi:
```
Model: gru | Activities: ['STANDING', 'WALKING', 'SITTING', 'BENDING', 'FALLING', 'LYING_STILL']
Input size: 239
```

---

## Bước 2: Chạy Inference Trên Video URFD

```powershell
# Demo với video fall
.tools\uv\uv.exe run fallguard infer-video `
    data\raw\urfd\cam0\fall-01-cam0-d1.avi `
    --checkpoint artifacts\urfd_activity_v1\best.pt `
    --config configs\activity_v1.yaml `
    --output runtime\results\fall-01-demo.mp4

# Xem kết quả
Start-Process "runtime\results\fall-01-demo.mp4"
```

Video output sẽ hiển thị **3 dòng overlay**:
- `STATE  NORMAL` (màu xanh lá) hoặc `CONFIRMED_FALL` (màu đỏ)
- `Posture UPRIGHT   Fall 3.2%`
- `Activity STANDING` (màu xanh nhạt — mới trong Phase 1)

---

## Bước 3: Chạy Batch Evaluation Trên Toàn Bộ Test Set

```powershell
.tools\uv\uv.exe run fallguard evaluate `
    artifacts\urfd_activity_v1\best.pt `
    --data-dir data\processed\urfd_preview `
    --split test
```

---

## Bước 4: Khởi Động API Server

```powershell
.tools\uv\uv.exe run fallguard serve `
    --checkpoint artifacts\urfd_activity_v1\best.pt `
    --config configs\activity_v1.yaml
```

Mở browser: http://127.0.0.1:8000/docs

Thử endpoint `POST /api/v1/skeleton/predict` với JSON:
```json
{
  "window": [[...239 features per frame, 40 frames...]]
}
```

Response sẽ bao gồm:
```json
{
  "posture": "UPRIGHT",
  "fall_probability": 0.032,
  "detected_activity": "STANDING",
  "activity_probabilities": {
    "STANDING": 0.85,
    "WALKING": 0.05,
    "SITTING": 0.04,
    "BENDING": 0.02,
    "FALLING": 0.02,
    "LYING_STILL": 0.02
  }
}
```

---

## Bước 5: Kiểm Tra Tương Thích Ngược

```powershell
# Checkpoint cũ KHÔNG có activity head — phải vẫn hoạt động
.tools\uv\uv.exe run python -c "
from fallguard.models.predictor import TemporalPredictor
import numpy as np
p = TemporalPredictor.from_checkpoint('artifacts/urfd_preview_gru/best.pt', device='cpu')
pred = p.predict(np.zeros((10, 239), dtype='float32'))
print('activity:', pred.activity)          # None
print('fall_prob:', round(pred.fall_probability, 3))
assert pred.activity is None, 'Backward compat broken!'
print('OK: old checkpoint still works')
"
```

---

## Lưu Ý Quan Trọng

- **Hệ thống KHÔNG chẩn đoán y tế.** Đây là công cụ hỗ trợ cảnh báo, không thay thế nhân viên y tế.
- Độ chính xác của activity recognition bị giới hạn bởi pseudo-labels (xem `01_phase1_activity_vi.md`).
- WALKING và BENDING rất hiếm trong dữ liệu hiện tại — mô hình ít khi dự đoán hai lớp này.
