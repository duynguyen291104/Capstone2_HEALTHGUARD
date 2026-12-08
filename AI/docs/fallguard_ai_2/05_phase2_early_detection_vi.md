# FallGuard AI 2.0 — Phase 2: Phát Hiện Ngã Sớm (Early Fall Detection)

> Tài liệu kỹ thuật tiếng Việt — dùng cho bảo vệ đồ án capstone.

---

## 1. Vấn Đề Phase 2 Giải Quyết

### 1.1 Độ trễ phát hiện của Phase 1

Mô hình Phase 1 (w=40, 20fps) cần **40 khung hình** trước khi đưa ra dự đoán đầu tiên:

```
t=0s    Người bắt đầu ngã
t=2.0s  Buffer đủ 40 frames → prediction đầu tiên
t=2.0s+ State machine xác nhận CONFIRMED_FALL
```

Với cấu hình mặc định, **độ trễ warm-up là 2.0 giây**. Trong tình huống khẩn cấp y tế, 2 giây là rất lâu.

### 1.2 Mục tiêu Phase 2

- Giảm **warm-up delay** từ 2.0s xuống ~0.5s (window w=10)
- Không thay đổi kiến trúc GRU — chỉ thay đổi kích thước cửa sổ và logic buffer
- Giữ nguyên **strict causality**: không dùng dữ liệu tương lai
- So sánh thực nghiệm: w=10 vs w=40 (baseline Phase 1)

---

## 2. Kiến Trúc Kỹ Thuật

### 2.1 CausalSequenceBuffer — Mở Rộng

```python
class CausalSequenceBuffer:
    def __init__(
        self,
        window_size: int = 40,
        stride: int = 5,
        min_frames_for_prediction: int = 0,  # Phase 2: mới thêm
    )
```

**Tham số mới `min_frames_for_prediction`:**
- `0` (mặc định): giữ nguyên hành vi Phase 1 — chờ đủ `window_size` frames
- `k > 0`: cho phép dự đoán khi buffer có ≥ `k` frames, trước khi đầy

Điều này đảm bảo **backward compatibility** — hệ thống Phase 1 không bị ảnh hưởng.

### 2.2 padded_window() — Đệm Nhân Quả

Khi buffer chưa đầy (chỉ có `n < window_size` frames), ta cần tạo cửa sổ đủ `window_size`:

```
Buffer hiện tại:  [f0, f1, f2]   (n=3, window_size=10)
padded_window():  [f0, f0, f0, f0, f0, f0, f0, f0, f1, f2]
                   ←─────────── 7 padding ──────────→ ←real→
```

**Quy tắc bất biến:** Frame đệm = frame *sớm nhất* hiện có (f0). Không bao giờ dùng frame tương lai. Đây là đảm bảo nhân quả (causal) — tính chất bắt buộc cho hệ thống real-time.

### 2.3 Logic `ready` Property

```python
@property
def ready(self) -> bool:
    effective_min = self._effective_min_frames  # min(min_frames, window_size)
    if len(self._frames) < effective_min:
        return False
    # Kiểm tra stride: chỉ fire mỗi `stride` frames
    return (self._frames_seen - effective_min) % self.stride == 0
```

**Ví dụ với w=10, min_frames=3, stride=2:**
```
Frame 0: frames=1, chưa đủ (1 < 3) → không fire
Frame 1: frames=2, chưa đủ (2 < 3) → không fire
Frame 2: frames=3, đủ + (3-3)%2=0 → FIRE (prediction đầu tiên tại 0.1s!)
Frame 3: frames=4, đủ + (4-3)%2=1 → không fire
Frame 4: frames=5, đủ + (5-3)%2=0 → FIRE
...
```

### 2.4 Multi-Scale Window Design

| Config | Window | Stride | Warm-up | Stride gap | Total delay* |
|--------|--------|--------|---------|------------|--------------|
| Phase 1 (w40) | 40 | 5 | 2.00s | 0.25s | ~2.25s |
| Phase 2 (w10) | 10 | 2 | 0.50s | 0.10s | ~0.60s |
| Phase 2 (w20) | 20 | 4 | 1.00s | 0.20s | ~1.20s |

*Total delay = warm-up + stride_gap + state_machine_min. Tính lý thuyết theo 20fps.

---

## 3. Thực Nghiệm và Kết Quả

### 3.1 Dữ Liệu

```
w=40 (Phase 1): train=5,542 / val=946 / test=156 cửa sổ [40, 239]
w=10 (Phase 2): train=2,638 / val=455 / test=522 cửa sổ [10, 239]
```

**Tại sao w=10 có nhiều cửa sổ hơn?** Window nhỏ hơn → nhiều cửa sổ hơn từ cùng chuỗi video. Stride=2 (thay vì stride=5) → overlap cao hơn → nhiều training samples hơn.

### 3.2 So Sánh Kết Quả Trên Tập Test

| Metric | w=40 (Phase 1) | **w=10 (Phase 2)** | Nhận xét |
|--------|----------------|---------------------|----------|
| **Posture accuracy** | 0.878 | 0.805 | w10 kém hơn 7.3% |
| **Posture macro F1** | 0.650 | 0.732 | w10 tốt hơn 8.2% (F1) |
| **Event precision** | 0.375 | 0.544 | w10 tốt hơn — ít FP theo window |
| **Event recall** | 1.000 | 0.705 | w10 bỏ sót 30% fall windows |
| **Event F1** | 0.545 | 0.614 | w10 tốt hơn nhẹ |
| **Event-level F1** | **0.600** | 0.381 | **w40 tốt hơn 57%** |
| **False alarms/video** | **0.444** | 1.300 | **w10 báo nhầm 3x nhiều hơn** |
| **Detection delay** | 0.0s | **0.35s (median)** | w10 nhanh hơn (nhưng từ baseline 0.0s) |

### 3.3 Phân Tích Event-Level Chi Tiết

**Phase 1 (w=40):**
- Ground truth fall events: 3 | Predicted: 7
- TP=3, FP=4, FN=0 → Precision=0.43, Recall=1.0
- Detection delay: 0.0s (tất cả 3 sự kiện)

**Phase 2 (w=10):**
- Ground truth fall events: 4 | Predicted: 17
- TP=4, FP=13, FN=0 → Precision=0.24, Recall=1.0
- Detection delay: [0.5, 0.2, 0.9, 0.2]s → median=0.35s

**Điểm quan trọng về detection delay:** w10 có delay 0.35s trên test set do ngưỡng xác nhận state machine (`fallen_min_seconds=0.30s`). Trong thực tế real-time, w10 có thể đưa ra prediction *trước* w40 đến 1.5s (do warm-up ngắn hơn). Nhưng khi đánh giá trên video đã có đủ frame, sự khác biệt warm-up không được tính vào detection delay.

### 3.4 Lý Giải Tại Sao w=10 Có Nhiều False Alarm Hơn

```
Nguyên nhân vật lý: Window 10 frames (0.5s) không đủ
thông tin thời gian để phân biệt:
  - Cúi người nhanh ↔ bắt đầu ngã
  - Đứng lên nhanh ↔ bước đầu của ngã

Window 40 frames (2.0s) bao phủ toàn bộ quỹ đạo ngã
→ GRU có thể học pattern "tăng tốc → tiếp đất → nằm im"
→ phân biệt tốt hơn với chuyển động ngắn
```

---

## 4. Cấu Hình State Machine Theo Window Size

State machine được điều chỉnh để phù hợp với cadence prediction của từng window:

| Tham số | w=40 | w=20 | w=10 | Giải thích |
|---------|------|------|------|------------|
| `possible_fall_min_seconds` | 0.12s | 0.08s | 0.05s | Thời gian duy trì "possible" trước khi lên "verifying" |
| `fallen_min_seconds` | 0.80s | 0.40s | 0.30s | Thời gian nằm im để xác nhận |
| `recovery_upright_seconds` | 1.0s | 0.75s | 0.50s | Thời gian đứng thẳng để recover |
| `cooldown_seconds` | 5.0s | 5.0s | 5.0s | Không thay đổi |

**Lý do giảm threshold theo window:** Window nhỏ hơn cung cấp prediction thường xuyên hơn (stride ngắn hơn). Nếu giữ nguyên `fallen_min_seconds=0.80s`, w=10 sẽ dễ xác nhận hơn vì nó nhận được nhiều prediction hơn trong cùng khoảng thời gian → cần giảm threshold để tránh xác nhận quá dễ.

---

## 5. Tính Toán Độ Trễ Lý Thuyết

Phân tích từng thành phần độ trễ khi dùng trong ứng dụng real-time:

```
Thành phần 1: Warm-up buffer
  w=40: 40 frames / 20fps = 2.00s  ← nút cổ chai chính
  w=10: 10 frames / 20fps = 0.50s  ← giảm 1.5s

Thành phần 2: Stride gap (thời gian giữa 2 lần prediction)
  w=40: stride=5 / 20fps = 0.25s
  w=10: stride=2 / 20fps = 0.10s

Thành phần 3: State machine confirmation
  w=40: fallen_min=0.80s
  w=10: fallen_min=0.30s

Tổng lý thuyết:
  w=40: 2.00 + 0.25 + 0.80 = 3.05s
  w=10: 0.50 + 0.10 + 0.30 = 0.90s
  → Cải thiện: 2.15s (~70%)
```

---

## 6. Đảm Bảo Nhân Quả (Causal Guarantee)

Hệ thống real-time BẮT BUỘC phải không dùng thông tin tương lai. Chúng tôi đảm bảo điều này qua:

1. **`padded_window()`** chỉ dùng frame hiện tại và quá khứ:
   ```python
   pad_count = self.window_size - n
   return (frames[0],) * pad_count + frames  # frames[0] = frame cũ nhất
   ```

2. **Không `look-ahead`** trong GRU: GRU xử lý sequence theo chiều thời gian tuyến tính, không có bidirectional.

3. **Kiểm thử tự động** (`test_buffer_early_causal_no_future_frames`): xác nhận frame có `index > current_index` không bao giờ xuất hiện trong padded_window.

---

## 7. Kiểm Thử Phase 2 (18 Test Cases)

| Nhóm test | Số lượng | Tình trạng |
|-----------|----------|------------|
| Buffer backward compatibility | 2 | ✅ Pass |
| Early prediction firing | 2 | ✅ Pass |
| padded_window() causal correctness | 3 | ✅ Pass |
| InferencePipeline early mode | 2 | ✅ Pass |
| State machine timing | 3 | ✅ Pass |
| Multi-window comparison | 2 | ✅ Pass |
| EventDetectionConfig validation | 3 | ✅ Pass |
| **Tổng** | **18** | **✅ 18/18 Pass** |

Bao gồm 105 test cũ từ Phase 1 → **123/123 tests passing**.

---

## 8. Kết Luận và Khuyến Nghị

| Tiêu chí | Phase 1 (w=40) | Phase 2 (w=10) | Khuyến nghị |
|----------|----------------|----------------|-------------|
| Warm-up delay (real-time) | 2.0s | **0.5s** | w=10 tốt hơn rõ ràng |
| Event-level F1 | **0.600** | 0.381 | w=40 tốt hơn |
| False alarms/video | **0.444** | 1.300 | w=40 tốt hơn |
| Posture accuracy | **0.878** | 0.805 | w=40 tốt hơn |
| Bỏ sót fall | **0** | 0 | Ngang nhau |

**Đề xuất triển khai:** Dùng w=40 (Phase 1) làm mô hình chính. Trong tương lai, có thể thử w=20 như điểm cân bằng giữa tốc độ phát hiện và độ chính xác. w=10 phù hợp cho ngữ cảnh cần phản ứng nhanh nhưng chấp nhận nhiều false alarm hơn (ví dụ: gửi cảnh báo tạm thời, không phải gọi cấp cứu ngay).

---

## 9. Câu Hỏi Hội Đồng Dự Kiến

### Q1: Tại sao không dùng bidirectional GRU để cải thiện độ chính xác?

**Trả lời:** Bidirectional GRU xử lý cả chiều thuận và ngược — tức là nó nhìn vào *tương lai* của chuỗi. Điều này vi phạm yêu cầu **nhân quả (causality)** của hệ thống real-time. Khi camera đang quay và người vừa bắt đầu ngã ở giây t=1.0s, hệ thống không thể biết điều gì xảy ra ở t=1.5s. Bidirectional GRU chỉ hợp lệ trong offline processing (xử lý video đã quay xong), không phải real-time.

---

### Q2: `min_frames_for_prediction=0` có nghĩa là gì?

**Trả lời:** Đây là giá trị mặc định, tương đương "chờ đủ `window_size` frame". Giá trị `0` được chọn vì nó không gây nhầm lẫn với "cần 0 frame để dự đoán" — thay vào đó, nó kích hoạt code path cũ với `effective_min = window_size`. Điều này đảm bảo **backward compatibility** hoàn toàn: mọi model Phase 1 không cần thay đổi config.

---

### Q3: Tại sao `padded_window()` dùng frame đầu tiên thay vì zero-padding?

**Trả lời:** Padding bằng zero tạo ra "frame ảo" không tồn tại trong không gian đặc trưng đã học. Frame đầu tiên là frame *thật* đã được chuẩn hóa — GRU xử lý nó như một trạng thái đứng yên ban đầu. Nếu padding bằng zero, GRU sẽ nhận chuỗi giá trị null → thay đổi đột ngột khi frame thật bắt đầu → dự đoán không ổn định trong giai đoạn warm-up.

---

### Q4: Làm thế nào để đo "detection delay" trong thực tế?

**Trả lời:** Detection delay trong code được đo là: `t_confirmed_fall - t_fall_event_start`, trong đó `t_fall_event_start` là timestamp của frame đầu tiên được gán nhãn fall event trong ground truth URFD. Đây là cách đo thực nghiệm. Trong deployment thực tế, `t_fall_event_start` không biết trước — ta chỉ biết khi nào hệ thống phát cảnh báo. Giá trị âm (như w=40 có delay=0.0s) nghĩa là hệ thống xác nhận đúng lúc sự kiện bắt đầu theo annotation.

---

### Q5: Với w=10, sao detection delay = 0.35s thay vì gần 0?

**Trả lời:** Mặc dù warm-up buffer chỉ cần 0.5s, **state machine** vẫn cần duy trì tín hiệu ngã trong `fallen_min_seconds=0.30s` trước khi chuyển sang CONFIRMED_FALL. Đây là cơ chế lọc nhiễu — nếu một người cúi người 0.1s rồi đứng lên, không nên xác nhận là ngã. Do đó, tổng delay thực tế = warm-up(0.5s) + fallen_min(0.30s) - overlap = khoảng 0.35-0.50s trên test set.

---

### Q6: Tập test chỉ có 3-4 fall event — kết quả có đáng tin không?

**Trả lời:** Đây là hạn chế thực sự của URFD. Với 9 chuỗi test (trong đó 4-5 chuỗi fall), event-level metrics có **confidence interval rất rộng**. Ví dụ, thêm 1 false positive làm precision giảm từ 0.43 xuống 0.38. Chúng tôi **không** tuyên bố kết quả có ý nghĩa thống kê — chỉ báo cáo con số thực đo được, kèm cảnh báo về kích thước tập test nhỏ.

---

### Q7: Tại sao không huấn luyện lại w=20 cùng với w=10?

**Trả lời:** Do ràng buộc thời gian và tài nguyên GPU. w=20 là điểm trung gian giữa w=10 và w=40. Kết quả w=10 cho thấy window nhỏ hơn đánh đổi false alarm rate để lấy warm-up ngắn hơn. w=20 sẽ nằm ở đâu đó giữa hai điểm này — nhưng không thể khẳng định mà không có dữ liệu thực nghiệm. Đây là hướng nghiên cứu tiếp theo.

---

### Q8: `EMA_alpha=0.40` được chọn như thế nào?

**Trả lời:** EMA (Exponential Moving Average) với alpha=0.40 nghĩa là 40% trọng số từ giá trị mới, 60% từ lịch sử. Giá trị này được chọn theo kinh nghiệm để: (a) phản ứng đủ nhanh với fall signal thật, (b) không bị "nhiễu" bởi một prediction cao đột ngột. Với 20fps và stride=5, mỗi 0.25s có một prediction mới. Alpha=0.40 cho phép EMA "quên" prediction cũ sau khoảng 2-3 bước (~0.5-0.75s).

---

### Q9: Activity head trong Phase 2 có được huấn luyện không?

**Trả lời:** Có — activity head được giữ nguyên từ Phase 1, nhưng với w=10 thì số frame ngữ cảnh ít hơn. Activity pseudo-label được tính lại cho dataset w=10 dựa trên cùng quy tắc heuristic. Tuy nhiên, vì activity không phải ground truth, chúng tôi không dùng activity metrics để so sánh Phase 1 vs Phase 2.

---

### Q10: Hệ thống có thể bỏ sót ngã không? (False Negative)

**Trả lời:** Trên tập test: **cả w=40 và w=10 đều không bỏ sót fall nào (FN=0)**. Tuy nhiên, cần lưu ý:
1. Tập test chỉ có 3-4 fall events — không đủ để kết luận mạnh.
2. Nếu người ngã nằm im (không có post-fall motion), model có thể không xác nhận CONFIRMED_FALL vì `fallen_min_seconds` yêu cầu tín hiệu liên tục.
3. URFD không có test cases ngã không điển hình (ngã chậm, ngã ngồi).

---

### Q11: MediaPipe Pose ảnh hưởng đến hệ thống như thế nào?

**Trả lời:** MediaPipe là bước trích xuất đặc trưng **trước** model. Nếu MediaPipe không detect được pose (người bị che khuất, camera góc lạ, ánh sáng kém), `PoseFrame` sẽ có `valid=False`. Các frame không valid được lọc bỏ trước khi vào buffer. Nếu quá nhiều frame không valid liên tiếp, buffer không đủ frame để predict → hệ thống "im lặng" (không phát cảnh báo). Đây là failure mode cần xử lý trong Phase 3.

---

### Q12: Tại sao dùng GRU thay vì LSTM hoặc Transformer?

**Trả lời:** 
- **GRU vs LSTM**: GRU đơn giản hơn (ít tham số hơn), thường hội tụ nhanh hơn trên dataset nhỏ như URFD. Với sequence 10-40 frames, GRU đủ mạnh để bắt long-range dependency.
- **GRU vs Transformer**: Transformer cần nhiều dữ liệu để học positional attention hiệu quả. URFD có ~5,500 windows — quá nhỏ cho Transformer. Ngoài ra, GRU có overhead thấp hơn đáng kể trong real-time inference.

---

### Q13: FallStateMachine hoạt động như thế nào?

**Trả lời:** State machine có 5 trạng thái:
```
NORMAL → POSSIBLE_FALL → VERIFYING → CONFIRMED_FALL → RECOVERED
```

Chuyển trạng thái dựa trên EMA của fall probability:
- `NORMAL → POSSIBLE_FALL`: EMA(p_fall) ≥ 0.70 trong ≥ 0.05s
- `POSSIBLE_FALL → VERIFYING`: Posture chuyển sang LYING trong ≥ 0.30s  
- `VERIFYING → CONFIRMED_FALL`: Duy trì trạng thái ≥ fallen_min_seconds
- `CONFIRMED_FALL → RECOVERED`: Posture = UPRIGHT liên tục ≥ 0.50s

EMA giúp lọc nhiễu — một prediction sai lẻ không đủ để kích hoạt chuỗi trạng thái.

---

### Q14: Sự khác biệt giữa "event precision" và "event-level precision"?

**Trả lời:** 
- **Event precision (window-level)**: Trên mỗi cửa sổ 10/40 frames, model dự đoán có fall hay không. Precision = TP_windows / (TP_windows + FP_windows).
- **Event-level precision**: Nhóm predictions theo video. Nếu một video có bất kỳ TP window nào được match với GT, tính là 1 TP. FP = số video không có fall nhưng model báo. Đây là metric thực tế hơn — người dùng quan tâm đến số lần báo nhầm/video, không phải số window nhầm.

---

### Q15: Hướng phát triển tiếp theo sau Phase 2?

**Trả lời:**
1. **Phase 3 — Demo End-to-End**: Tích hợp API FastAPI, SQLite, dashboard, Telegram alert. Test trên video thực.
2. **Multi-scale ensemble**: Kết hợp w=10 và w=40 — w=10 để cảnh báo sớm, w=40 để xác nhận.
3. **Camera-agnostic**: Test trên cam1 (góc camera khác của URFD) và dữ liệu ngoài URFD.
4. **Threshold calibration**: Tìm ngưỡng optimal dựa trên validation set thay vì dùng 0.5 cố định.
5. **Ground truth activity labels**: Thu thập annotation thủ công để thay thế pseudo-label, đặc biệt cho BENDING và WALKING.

---

*Ngày hoàn thành Phase 2: 2026-11-02*  
*Model Phase 2: `artifacts/urfd_early_w10/best.pt`*  
*Baseline Phase 1: `artifacts/urfd_activity_v1/best.pt` (đã đóng băng)*
