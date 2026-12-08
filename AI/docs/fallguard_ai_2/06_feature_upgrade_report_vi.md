# FallGuard AI 2.1 — Báo cáo nâng cấp chức năng

> Tài liệu kỹ thuật tiếng Việt cho đồ án capstone. Mọi con số trong báo cáo đến từ
> lần chạy thật được ghi lại trong `artifacts/feature_eval/results.json` và từ
> kết quả `pytest`; không có số liệu nào được ước lượng hay nhập tay.
> Thư mục `artifacts/` không nằm trong Git, nên file JSON được sinh lại bằng
> `scripts/evaluate_features.py` (xem §6).

## 1. Tóm tắt

Bốn chức năng được nâng cấp, chia thành hai nhóm:

| Nhóm | Chức năng | Trạng thái | Kết quả chính |
| --- | --- | --- | --- |
| 1 | **Xác minh theo ngữ cảnh hoạt động** (dùng activity head) | Hoàn thành, mặc định tắt | Không làm chậm hay bỏ sót ngã thật; **chưa giảm được báo động giả** trên URFD (xem §5) |
| 1 | **Điểm rủi ro 0–100 và giải thích** | Hoàn thành, luôn bật | Điểm đỉnh của chuỗi ngã cao hơn chuỗi ADL ở cả 3 split; ca nhập nhằng ở mức TRUNG BÌNH |
| 2 | **Leo thang cảnh báo** | Hoàn thành, mặc định tắt | Nhắc lại, mở rộng người nhận, nút Telegram, tự hủy khi người đứng dậy |
| 2 | **Dashboard thời gian thực** | Hoàn thành | Video MJPEG + WebSocket, banner cảnh báo, đếm ngược leo thang |

Toàn bộ tính năng mới đều **tương thích ngược**: cấu hình cũ (`mvp.yaml`, `activity_v1.yaml`, …) cho
hành vi y hệt trước đây; checkpoint cũ vẫn chạy.

Kết quả kiểm thử: **189 test pass** (123 test cũ + 66 test mới), `ruff` không phát sinh lỗi mới.

## 2. Bảng chức năng

| # | Chức năng | Mô tả ngắn | Mã nguồn chính | Cấu hình / API | Test |
| --- | --- | --- | --- | --- | --- |
| 1 | Xác minh theo ngữ cảnh | Bối cảnh lành tính (đứng, đi, ngồi, cúi) nâng ngưỡng xác nhận và kéo dài thời gian nằm yêu cầu; không bao giờ chặn hẳn | `inference/state_machine.py`, `inference/risk.py` | `event_detection.activity_aware`, `activity_min_probability`, `activity_confirm_penalty`, `activity_extra_lying_seconds` | `tests/test_risk_activity.py` (15) |
| 2 | Điểm rủi ro + giải thích | Tổng điểm có dấu, mỗi thành phần kèm lý do tiếng Việt | `inference/risk.py` | `metadata.risk_score / risk_band / risk_factors / explanation`; Telegram, overlay video, dashboard | `tests/test_risk_activity.py` |
| 3 | Leo thang cảnh báo | Nhắc lại theo bước, mở rộng người nhận, dừng khi có người xác nhận / người tự đứng dậy | `notifications/escalation.py`, `notifications/alerts.py`, `notifications/telegram.py`, `api/store.py` | `escalation.*`; `POST /v1/events/{id}/acknowledge`, `GET /v1/escalations`; nút Telegram | `tests/test_escalation.py` (29), `tests/test_live.py` |
| 4 | Dashboard thời gian thực | Phiên giám sát chạy nền, đẩy trạng thái qua WebSocket, video MJPEG | `live/monitor.py`, `live/hub.py`, `live/sources.py`, `api/live.py`, `web/` | `live.*`; `POST /v1/live/start`, `POST /v1/live/stop`, `GET /v1/live/status`, `GET /v1/live/sources`, `GET /v1/live/frame.jpg`, `GET /v1/live/stream.mjpg`, `WS /v1/live/ws` | `tests/test_live.py` (22) |

Cấu hình bật đủ cả bốn chức năng: `configs/risk_v1.yaml`.

## 3. Thiết kế chi tiết

### 3.1 Xác minh theo ngữ cảnh hoạt động

Activity head (6 lớp: STANDING, WALKING, SITTING, BENDING, FALLING, LYING_STILL) trước đây chỉ được
hiển thị. Nay `FallStateMachine` dùng nó theo nguyên tắc **an toàn trước tiên**:

- Hoạt động **lành tính** (đứng/đi/ngồi/cúi) với độ tin cậy ≥ `activity_min_probability` (0,60):
  - nâng ngưỡng xác suất xác nhận thêm `activity_confirm_penalty` (0,05);
  - yêu cầu thêm `activity_extra_lying_seconds` (1,0 giây) nằm liên tục trước khi xác nhận;
  - ghi bằng chứng "Benign activity context: confirmation delayed…".
- Hoạt động ngã/nằm bất động, hoặc độ tin cậy thấp, hoặc không có activity head: **không thay đổi gì**.

Activity head **chỉ có thể làm chậm** việc xác nhận, không thể chặn. Một nhãn activity sai không bao giờ
triệt tiêu cảnh báo ngã thật. Test `test_benign_context_never_blocks_confirmation` kiểm tra điều này cho cả
bốn hoạt động lành tính.

### 3.2 Điểm rủi ro và giải thích

Điểm là tổng các **điểm có dấu**, mỗi điểm gắn với một lý do:

| Thành phần | Điểm tối đa | Cách tính |
| --- | ---: | --- |
| Xác suất ngã | +50 | `50 × p` (p làm mịn khi chưa có ứng viên; p đỉnh của ứng viên khi đã mở) |
| Nằm liên tục | +25 | `25 × min(thời gian nằm / fallen_min_seconds, 1)` |
| Bất động | +25 | `25 × min(giây bất động / max(inactive_seconds, 3), 1)` |
| Hoạt động củng cố ngã | +10 | `10 × độ tin cậy` khi FALLING / LYING_STILL |
| Hoạt động lành tính | −15 | `−15 × độ tin cậy` khi STANDING / WALKING / SITTING / BENDING |
| Tự phục hồi | −40 | khi trạng thái RECOVERED |
| Chất lượng pose thấp | 0 | chỉ ghi chú "kém tin cậy" khi < 50% khớp hợp lệ |

Điểm bị cắt trong [0, 100]; mức: `< 35` THẤP, `< 65` TRUNG BÌNH, còn lại CAO.
Dùng xác suất **đỉnh** khi đã có ứng viên để một cú ngã đã xác nhận không "trông vô hại" khi bộ phân loại
dịu lại (test `test_confirmed_fall_keeps_high_score_after_probability_collapses`).

`risk_level` (LOW/MEDIUM/HIGH) vẫn bám theo **trạng thái** như cũ, nên API và dữ liệu cũ không đổi. Điểm
và lý do được thêm vào `metadata`, nên cột SQLite không cần đổi. Ví dụ lý do lấy từ server thật (video fall-19):

```text
Điểm rủi ro 85/100 (cao)
Xác suất ngã đỉnh 100% (+50 điểm)
Nằm liên tục 1.2 giây sau tín hiệu ngã (+25 điểm)
Hoạt động nhận diện: nằm bất động (99%) — củng cố nghi ngờ ngã (+10 điểm)
Chất lượng khung xương thấp (0/33 khớp) — kết quả kém tin cậy
```

Dòng cuối là đúng thực tế: ở khung dự đoán cuối của clip, MediaPipe không tìm thấy pose.
Hệ thống nói rõ thay vì giấu đi.

Điểm hiển thị ở: tin nhắn Telegram (kèm "Lý do:"), overlay video (`Risk NN/100`), cột Nguy cơ của
lịch sử sự kiện và panel dashboard.

### 3.3 Leo thang cảnh báo

```text
CONFIRMED_FALL ──► tin nhắn đầu (Telegram + webhook), nút [✅ Đã kiểm tra] [❌ Cảnh báo giả]
      │
      ├─ sau 60 s chưa ai xác nhận  ──► nhắc lại lần 1 → người liên hệ chính
      ├─ sau 180 s chưa ai xác nhận ──► nhắc lại lần 2 → người liên hệ dự phòng
      │
      └─ dừng khi: bấm nút Telegram | POST /acknowledge | gửi feedback | người tự đứng dậy
```

- `EscalationManager` thuần logic (không I/O, đồng hồ có thể tiêm vào) nên test chính xác theo giây mà không
  phải chờ thật.
- `AlertService` là điểm duy nhất biết cách gửi: tin đầu, nhắc lại, thông báo kết thúc cho đúng những người
  đã được báo. Người xử lý đầu tiên thắng; các xác nhận sau không ghi đè.
- Máy bị treo lâu chỉ phát **bước mới nhất** đã đến hạn (không spam).
- Khởi động lại server: `AlertService.restore()` đọc lại các ngã chưa xác nhận trong
  `escalation.restore_window_seconds` (mặc định 900 s) và tiếp tục từ `escalation_level` đã lưu.
- SQLite thêm 4 cột `ack_status, ack_by, ack_at, escalation_level` bằng migration `ALTER TABLE`; DB cũ
  được nâng cấp tại chỗ (test `test_old_databases_are_migrated_in_place`).
- Bảo mật nút Telegram: chỉ chat nằm trong danh sách người nhận đã cấu hình mới được xử lý cảnh báo;
  chat lạ bị từ chối (test `test_button_press_from_an_unknown_chat_is_rejected`).
- Biến môi trường mới: `FALLGUARD_TELEGRAM_ESCALATION_CHAT_IDS` (người liên hệ dự phòng; để trống thì
  bước "secondary" gửi lại cho người chính) và `FALLGUARD_TELEGRAM_POLLING=true` (bật vòng lặp nhận nút bấm).
- Cảnh báo từ **video tải lên** không leo thang: đó là phân tích lại clip đã ghi, không phải sự cố đang diễn ra.

### 3.4 Dashboard thời gian thực

`LiveMonitor` chạy một phiên mỗi lần trên thread nền: khung hình → pose → mô hình → state machine →
lưu/cảnh báo, rồi đẩy kết quả cho dashboard.

- Nguồn: webcam theo chỉ số, **video mẫu** trong thư mục cho phép (phát lại như luồng trực tiếp, hữu ích khi
  không có webcam), hoặc URL mạng nếu bật `live.allow_network_sources`.
- Chính sách nguồn (`resolve_source`): chặn path traversal, chặn file ngoài `live.allowed_video_dirs`,
  chặn URL mạng khi chưa bật. API chưa có xác thực nên đây là lớp phòng vệ cần thiết.
- Giữa các lần dự đoán (stride 5) khung hình vẫn giữ trạng thái gần nhất thay vì nhấp nháy về "khởi động".
  Chính lỗi này được phát hiện khi chạy server thật và đã có test riêng.
- Lỗi pose/nguồn không làm sập server: phiên chuyển sang `error` kèm thông báo; một phiên tại một thời điểm
  (HTTP 409 nếu đang chạy).
- Giao diện: video chú thích, điểm rủi ro và thanh mức, 6 chỉ số, biểu đồ xác suất/rủi ro, danh sách lý do,
  banner "PHÁT HIỆN TÉ NGÃ" với nút xác nhận, bảng đếm ngược leo thang, tự kết nối lại WebSocket.
  Trang mở muộn hoặc tải lại vẫn thấy cảnh báo chưa được xác nhận.

![Dashboard sau khi xác nhận ngã](img/dashboard_live_alert.png)

## 4. Kết quả kiểm thử

| Bộ test | Số test | Kết quả |
| --- | ---: | --- |
| Test có sẵn (Phase 1–2, API, Telegram, huấn luyện, …) | 123 | pass |
| `tests/test_risk_activity.py` — ngữ cảnh + điểm rủi ro | 15 | pass |
| `tests/test_escalation.py` — chính sách, dịch vụ, nút Telegram, migration | 29 | pass |
| `tests/test_live.py` — phiên live, WebSocket, MJPEG, leo thang qua API | 22 | pass |
| **Tổng** | **189** | **189 pass** |

Các test mới chạy hoàn toàn offline: Telegram, webhook, camera và pose đều là đối tượng giả; không có tin
nhắn thật nào được gửi. Bộ test thread (`test_live`, `test_escalation`) được chạy lặp 4 lần, cả 4 lần đều pass.

Kiểm tra bổ sung ngoài `pytest` (chạy server thật với checkpoint `urfd_activity_v1`, Telegram tắt):

| Kiểm tra | Kết quả |
| --- | --- |
| Phiên live phát lại `fall-19` qua WebSocket | Xác nhận ngã ở **2467 ms**, điểm rủi ro **84,8**, 1 alert, 67 trạng thái |
| `GET /v1/escalations` sau khi ngã | Có 1 mục chờ, bước 1 còn ~38 s |
| `POST /v1/events/{id}/acknowledge` | Ghi nhận người xử lý; danh sách chờ trở về rỗng |
| `GET /v1/live/stream.mjpg` | HTTP 200, `multipart/x-mixed-replace` |
| Nguồn `../../Windows/win.ini` | Từ chối: "outside the allowed directories" |
| Nguồn `rtsp://…` | Từ chối: "Network sources are disabled" |
| Ảnh chụp dashboard (Edge headless) | Hiển thị đúng banner, điểm, lý do, biểu đồ |
| **Bấm thật trên giao diện** (`scripts/ui_smoke_test.py`, Edge headless qua DevTools Protocol) | **36/36 kiểm tra pass**, không có lỗi JavaScript trong console |

Kịch bản bấm thật gồm: chọn video, tự bật "Video URFD", **Bắt đầu** → banner hiện → **Đã kiểm tra**;
lần 2 → **Cảnh báo giả**; **Dừng** một phiên lặp; bảng lịch sử hiển thị người xử lý và điểm rủi ro;
tải lại trang (F5) khi còn cảnh báo chưa xử lý thì banner được khôi phục. Server lưu đúng
`acknowledged` / `false_alarm` do `Dashboard` xử lý. Trong quá trình chạy thật phát hiện và sửa thêm:

- nút **Dừng** chỉ bật khi tin WebSocket tới (nay bật ngay theo phản hồi của lệnh start, và luồng video không bị nạp lại hai lần);
- hộp leo thang ẩn nhưng giữ nội dung cũ trong DOM (nay được dọn khi rỗng).

Telegram được **tắt** trong các lần chạy này (`FALLGUARD_TELEGRAM_ENABLED=false`).

## 5. Đo lường trên dữ liệu thật

Chạy `scripts/evaluate_features.py` (checkpoint `urfd_activity_v1`). So sánh cấu hình nền
`activity_v1.yaml` với cấu hình ngữ cảnh `risk_v1.yaml`. Hai cấu hình chỉ khác phần ngữ cảnh/leo thang/live.

### 5.1 Replay state machine trên window đã lưu (không có pose thô)

| Split | Chuỗi ngã | Ngã xác nhận (nền → ngữ cảnh) | ADL báo giả (nền → ngữ cảnh) | Peak risk TB ngã / ADL | AUC peak risk |
| --- | ---: | ---: | ---: | ---: | ---: |
| train* | 19 | 11 → 11 | 2/28 → 2/28 | 77,3 / 6,7 | 1,0 |
| validation | 5 | 1 → 1 | 0/6 → 0/6 | 66,2 / 0,2 | 1,0 |
| test | 3 | 2 → 2 | 0/6 → 0/6 | 73,4 / 15,4 | 1,0 |

\* Chuỗi train đã được mô hình nhìn thấy khi huấn luyện, nên chỉ mang tính tham khảo lạc quan.

Độ trễ xác nhận chênh lệch giữa hai cấu hình: **0 ms** ở cả ba split. Không chuỗi nào đổi kết quả.

### 5.2 Chín video demo (pipeline MediaPipe thật)

| Video | Kết quả (giống nhau ở cả hai cấu hình) | Peak risk |
| --- | --- | ---: |
| fall-19 | CONFIRMED_FALL @ 2450 ms | 84,8 |
| fall-20 | CONFIRMED_FALL @ 2450 ms | 79,0 |
| fall-06 | VERIFYING (ngã thật chưa đủ bằng chứng) | 53,8 |
| adl-02 | NORMAL | 0,0 |
| adl-07 | NORMAL | 4,7 |
| adl-10 | NORMAL | 0,0 |
| adl-16 | NORMAL | 0,0 |
| adl-23 | NORMAL (xác suất có spike nhưng bị từ chối) | 29,5 |
| adl-06 | VERIFYING (ứng viên giả) | 53,1 |

### 5.3 Diễn giải trung thực

1. **Xác minh theo ngữ cảnh chưa chứng minh được lợi ích trên URFD.** Kết quả không đổi ở bất kỳ chuỗi hay
   video nào. Nó an toàn (độ trễ 0 ms, không mất recall) nhưng cũng chưa giảm báo động giả. Lý do quan sát được:
   ứng viên giả khó nhất `adl-06` bị activity head gán **FALLING** với độ tin cậy ~0,95 trong 4 bước liên tiếp,
   tức không phải bối cảnh lành tính nên không có gì để nâng ngưỡng. Muốn có lợi ích thật cần activity head
   tốt hơn (dữ liệu có nhãn hoạt động thật, ví dụ UP-Fall) rồi đo lại bằng đúng script này.
2. **Điểm rủi ro phân tách tốt ở mức chuỗi nhưng biên mỏng ở ca nhập nhằng.** Ở test, ngã thật chưa xác nhận
   `fall-06` được 55,1 còn ADL giả `adl-06` được 52,9, chênh chỉ 2,2 điểm. Cả hai nằm ở mức TRUNG BÌNH, tức
   "cần người xem lại", còn hai ngã đã xác nhận đều CAO (≥ 80). Điểm này **không phải xác suất đã hiệu chỉnh** và
   không dùng để thay thế bộ xác nhận.
3. **Cỡ mẫu nhỏ.** Chỉ 3 chuỗi ngã ở test và 5 ở validation; AUC = 1,0 không nên diễn giải như hiệu năng tổng quát.
4. Replay offline không có pose thô nên không thực thi phần bất động và chất lượng pose; hai phần này chỉ được
   kiểm chứng bằng unit test và 9 video thật.
5. Các con số này **khác** bảng kết quả trong `README.md` (đo bằng cửa sổ có hiệu chỉnh ngưỡng trên checkpoint
   `urfd_preview_gru`); đây là phép đo khác trên checkpoint khác, không so sánh trực tiếp.

## 6. Cách chạy

```powershell
# Bật cả 4 chức năng (Telegram vẫn lấy từ .env)
fallguard serve --config configs/risk_v1.yaml --checkpoint artifacts/urfd_activity_v1/best.pt --open
```

Mở dashboard → panel "Giám sát thời gian thực" → chọn một video mẫu (tự bật "Video URFD" khi tên chứa `fall-`/`adl-`) →
"Bắt đầu". Muốn thử mà **không gửi Telegram thật**, đặt `FALLGUARD_TELEGRAM_ENABLED=false` trước khi chạy.

Đo lại số liệu §5: `.venv\Scripts\python scripts\evaluate_features.py` (kết quả ở `artifacts/feature_eval/results.json`).

## 7. Giới hạn và việc chưa làm

- **Telegram thật (đã thử một phần, 1 chat):** gửi ảnh kèm nút bấm thành công (HTTP 200), nhắc lại lần 1 và lần 2
  đúng hạn (30 s và 90 s sau cảnh báo đầu), vòng `getUpdates` chạy 67 lượt không lỗi và Telegram không có xung đột webhook.
  **Chưa kiểm chứng được lượt bấm nút** (nút → `getUpdates` → xác nhận → tin "đã xử lý"), vì trong 4 phút chờ không có
  ai bấm; phần này vẫn chỉ được test bằng đối tượng giả. Cần chạy lại với người bấm nút ngay khi tin tới.
- Giao diện đã được bấm thật bằng Edge headless (§4) nhưng **chưa thử trên Chrome/Firefox/Safari hay điện thoại thật**.
- Webcam chưa thử trên phần cứng trong phiên này; luồng đã được kiểm chứng bằng nguồn video phát lại và nguồn giả.
- API vẫn **chưa có xác thực**; chỉ nên chạy ở `127.0.0.1` hoặc sau reverse proxy có xác thực.
- Một phiên live tại một thời điểm, một người trong khung hình (`num_poses=1`); đa camera/đa người là Phase 5.
- Trạng thái leo thang nằm trong bộ nhớ và được khôi phục từ SQLite khi khởi động lại; không dành cho nhiều tiến trình server song song.
- Lệnh CLI `fallguard infer camera` chưa dùng `AlertService`; leo thang chỉ hoạt động qua server (`fallguard serve`).
- Trọng số của điểm rủi ro là thiết kế thủ công, chưa được tối ưu hay hiệu chỉnh trên dữ liệu.
