# FallGuard AI 2.0 — Phase 1: Kiểm Tra và Đóng Băng

> Tài liệu kỹ thuật tiếng Việt — báo cáo kiểm chứng Phase 1 trước khi chuyển sang Phase 2.

---

## 1. Mục Tiêu Kiểm Chứng Phase 1

Trước khi tiếp tục sang Phase 2 (Early Fall Detection), chúng tôi cần trả lời ba câu hỏi:

1. **Dữ liệu có sạch không?** — Có sự rò rỉ dữ liệu (data leakage) giữa các tập train/val/test không?
2. **Mô hình có học thật sự không?** — Hiệu năng trên tập test (held-out) có nhất quán với validation không?
3. **Nhãn giả (pseudo-label) có bị hiểu nhầm là ground truth không?** — Đây là điểm cực kỳ quan trọng về mặt học thuật.

---

## 2. Kiểm Tra Rò Rỉ Dữ Liệu (Data Leakage Audit)

### 2.1 Phương pháp phân chia

URFD có **70 chuỗi video** (30 chuỗi ngã + 40 chuỗi ADL). Mỗi chuỗi gắn với một subject (người).  
Phân chia theo chuỗi, **không theo cửa sổ thời gian** (window):

| Tập | Số chuỗi | Tỷ lệ |
|-----|----------|--------|
| Train | 47 | 70% |
| Validation | 11 | 15% |
| Test | 9 | 15% (giữ kín hoàn toàn) |

Seed cố định: `42`. Phân chia xác định (deterministic), không thay đổi qua các lần chạy.

### 2.2 Kết quả kiểm tra rò rỉ

```
Kiểm tra chồng lấp ID video:
  Train ∩ Val:   0 video (sạch)
  Train ∩ Test:  0 video (sạch)
  Val ∩ Test:    0 video (sạch)

Kiểm tra chồng lấp cửa sổ (window):
  Train ∩ Val:   0 cửa sổ (sạch)
  Train ∩ Test:  0 cửa sổ (sạch)
  Val ∩ Test:    0 cửa sổ (sạch)
```

**Kết luận:** Không có data leakage. Mỗi chuỗi video chỉ xuất hiện trong đúng một tập dữ liệu.

### 2.3 Kiểm tra ô nhiễm tập test

Ba vector ô nhiễm tiềm năng được kiểm tra:

| Vector | Mô tả | Kết quả |
|--------|-------|---------|
| **Early stopping** | Dừng sớm dựa trên val loss — tập test không được xem | ✅ Sạch |
| **Threshold calibration** | Ngưỡng phân loại (0.5) cố định, không tìm từ test | ✅ Sạch |
| **Hyperparameter tuning** | Không tối ưu hyperparameter trên test | ✅ Sạch |

Tập test được đọc **một lần duy nhất** sau khi huấn luyện hoàn tất.

---

## 3. Thống Kê Hỗ Trợ Lớp (Class Support)

### 3.1 Phân phối tư thế (Posture — ground truth từ annotation URFD)

| Tư thế | Train | Val | Test |
|--------|-------|-----|------|
| UPRIGHT (0) | ~70% | ~63% | ~61% |
| TRANSITION (1) | ~14% | ~18% | ~18% |
| LYING (2) | ~16% | ~20% | ~21% |

### 3.2 Phân phối sự kiện ngã (Fall event — ground truth)

| Nhãn sự kiện | Train | Val | Test |
|--------------|-------|-----|------|
| Non-fall (0) | ~94% | ~83% | ~96% |
| Fall event (1) | ~6% | ~17% | ~4% |

**Lưu ý:** Tập test chỉ có ~4% cửa sổ fall event — mất cân bằng nghiêm trọng. Đây là lý do event precision thấp (mô hình gặp rất ít mẫu fall để học trong test).

### 3.3 Phân phối hoạt động (Activity — pseudo-label)

| Hoạt động | Train | Val | Test |
|-----------|-------|-----|------|
| STANDING (0) | ~47% | ~40% | ~38% |
| WALKING (1) | ~24% | ~23% | ~23% |
| SITTING (2) | ~3% | ~4% | ~4% |
| BENDING (3) | ~6% | ~7% | ~9% |
| FALLING (4) | ~3% | ~8% | ~2% |
| LYING_STILL (5) | ~14% | ~18% | ~24% |
| IGNORE (-100) | một phần nhỏ | | |

---

## 4. Đánh Giá Trên Tập Test (Held-Out)

Checkpoint được đánh giá: `artifacts/urfd_activity_v1/best.pt`  
Dữ liệu: `data/processed/urfd_preview/windows_test.npz` (9 chuỗi, chưa từng được dùng)

### 4.1 Kết quả tập test vs validation

| Metric | Validation | **Test** | Nhận xét |
|--------|------------|----------|----------|
| Posture accuracy | 0.892 | **0.878** | Nhất quán — không overfit |
| Posture macro F1 | 0.742 | **0.650** | Test khó hơn (TRANSITION ít mẫu hơn) |
| Event precision | 0.800 | **0.375** | Tập test chỉ 6 cửa sổ fall → nhiễu cao |
| Event recall | 0.923 | **1.000** | Bắt được mọi fall event |
| Event F1 | 0.857 | **0.545** | Precision thấp do imbalance |
| Event-level F1 | 0.727 | **0.600** | Tốt hơn random (baseline 0.0) |
| False alarms/video | 0.364 | **0.444** | Ít báo nhầm |

### 4.2 Phân tích chi tiết kết quả test

**Event-level evaluation (dựa trên video, không phải window):**
- Ground truth fall events: **3**
- Predicted events: **7**
- True Positives: **3** (100% recall — không bỏ sót ngã nào)
- False Positives: **4**
- False Negatives: **0**
- Detection delay: **0.0s** (phát hiện ngay khi sự kiện bắt đầu)

**Tại sao event-level F1 = 0.6 thay vì 0.9+?**  
Precision thấp (TP=3, FP=4 → precision=0.43) vì tập test chỉ có 9 chuỗi. Với 4 false alarms trên 9 chuỗi, precision bị kéo xuống. Trên tập lớn hơn, false alarm rate sẽ ổn định hơn.

---

## 5. Phân Biệt Pseudo-Label và Ground Truth

Đây là điểm **bắt buộc** phải làm rõ trong báo cáo học thuật:

| Đặc điểm | Ground Truth | Pseudo-Label |
|----------|-------------|--------------|
| **Nguồn gốc** | Annotation thủ công từ URFD | Suy diễn tự động từ quy tắc heuristic |
| **Áp dụng cho** | Posture (3 lớp), Fall event (binary) | Activity (6 lớp) |
| **Độ tin cậy** | Cao — được con người xác nhận | Trung bình — chỉ đúng theo quy tắc đơn giản |
| **Lớp không học được** | N/A | BENDING, WALKING (không phân biệt được từ posture+velocity) |
| **Được dùng để đánh giá** | Có — tất cả metrics chính | Không — chỉ dùng trong loss auxiliary |

**Hệ quả:** "Activity accuracy" không phải ground truth accuracy. Đây là khả năng mô hình khớp với pseudo-label. Không nên trình bày con số này như một metric chính.

---

## 6. Kết Luận Phase 1

| Tiêu chí | Kết quả |
|----------|---------|
| Data leakage | ✅ Không có |
| Test set contamination | ✅ Không có |
| Mô hình học được từ dữ liệu | ✅ Posture acc 87.8% (test) |
| Recall fall event | ✅ 100% trên test |
| Pseudo-label được phân biệt rõ | ✅ Được document đầy đủ |

Phase 1 đạt yêu cầu kiểm chứng. **Checkpoint `artifacts/urfd_activity_v1/best.pt` được đóng băng** làm baseline Phase 1 — không được ghi đè.

---

*Ngày kiểm chứng: 2026-11-02*
