# 12 — Hệ thống FallGuard AI hoạt động thế nào và tất cả các cách chạy

> Nguyên mẫu nghiên cứu (capstone), không phải thiết bị y tế. Tài liệu này đi sâu hơn `10_huong_dan_chay_vi.md` (chạy nhanh) và `11_theo_doi_vi.md` (theo dõi tiến độ).
> Mỗi cách chạy có ghi trạng thái kiểm chứng: **Đã chạy** nghĩa là mình đã chạy thật ngày 30/11/2026 trên máy này. **Chưa chạy** nghĩa là lệnh lấy từ mã nguồn và tài liệu của dự án, chưa chạy trong lần kiểm thử này.

## Mục lục

1. Hệ thống làm gì, theo từng bước
2. Các cách chạy (bảng tổng hợp)
3. Chi tiết từng cách chạy
4. Cấu hình: biến môi trường, file YAML, thứ tự ưu tiên
5. Bên trong: phát hiện, rủi ro, leo thang, cơ sở dữ liệu, chatbot, gọi video
6. Chất lượng mô hình đo được và giới hạn
7. Quyền riêng tư và an toàn
8. Câu hỏi thường gặp

---

## 1. Hệ thống làm gì, theo từng bước

```
Camera / file video
   │  khung hình BGR
   ▼
MediaPipe Pose (1 người, 33 điểm)              ← pose/
   │  PoseFrame: landmarks[33,4], valid, timestamp
   ▼
Bộ đệm nhân quả 40 khung @ 20 FPS, bước 5      ← inference/buffer.py
   │  cửa sổ chỉ chứa khung đã qua
   ▼
Đặc trưng: đặt gốc ở hông, chia theo thân,     ← features/preprocessing.py
vận tốc, hình học  → 239 đặc trưng/khung        (phải giống lúc huấn luyện)
   ▼
Mô hình thời gian (GRU / LSTM / TCN nhân quả)   ← models/temporal.py
   │  3 đầu ra: tư thế (3 lớp), xác suất ngã, hoạt động (6 lớp, tùy chọn)
   ▼
Máy trạng thái                                  ← inference/state_machine.py
NORMAL → POSSIBLE_FALL → VERIFYING → CONFIRMED_FALL   (hoặc RECOVERED)
   │  quyết định chỉ dựa trên xác suất ngã + tư thế, theo thời gian thật
   ▼
Điểm rủi ro 0-100 + lý do (tiếng Việt)          ← inference/risk.py
   ▼
AlertService: Telegram, webhook, nhắc leo thang ← notifications/alerts.py
   ▼
SQLite hoặc PostgreSQL ← FastAPI ← Dashboard, Ask FallGuard, biểu đồ, gọi video
```

Các quy tắc cốt lõi:
- **Nhân quả:** suy luận không bao giờ dùng khung tương lai. Khi đệm còn thiếu, khung sớm nhất được lặp lại.
- **Một người:** `num_poses=1`. `camera_id` và `person_id` chỉ là nhãn lưu cùng sự kiện, không phải theo dõi nhiều người.
- **Hoạt động không chặn cảnh báo:** đầu ra hoạt động (đi, ngồi, cúi...) chỉ hiển thị và có thể nâng ngưỡng xác nhận, không bao giờ chặn hẳn một cảnh báo.
- **Mô hình dự phòng an toàn:** nếu không nạp được checkpoint, hệ thống dùng `DummyClassifier`, loại này **không bao giờ báo động**. Luôn kiểm tra `fallback_model` ở `/health`.
- **Nhãn URFD là nhãn tư thế:** `-1/0/1` là đứng/chuyển tiếp/nằm, không phải nhãn ngã. Nhãn sự kiện ngã được suy ra riêng trong các chuỗi ngã, và mọi chuỗi sinh hoạt (kể cả nằm cố ý) luôn là âm.

## 2. Các cách chạy (bảng tổng hợp)

| # | Cách chạy | Lệnh chính | Dùng khi | Trạng thái |
|---|---|---|---|---|
| A | Demo offline (dữ liệu tổng hợp) | `fallguard demo --epochs 3` | Kiểm tra nhanh pipeline huấn luyện + đánh giá, không cần dữ liệu | Đã chạy |
| B | Suy luận trên file video | `fallguard infer video <mp4> ...` | Phân tích một video, ra video chú thích và JSON | Đã chạy (16 video) |
| C | Suy luận webcam | `fallguard infer camera --source 0 ...` | Theo dõi trực tiếp trong cửa sổ desktop | Chưa chạy |
| D | Server + dashboard | `fallguard serve ...` | Giao diện web, API, lịch sử, cảnh báo | Đã chạy |
| D1 | Giám sát trực tiếp trên dashboard | Nút Start (webcam hoặc video demo) | Trình diễn thời gian thực, có cảnh báo và leo thang | Đã chạy (qua test giao diện) |
| D2 | Tải video lên dashboard | Trang chủ, biểu mẫu chọn file rồi bấm "Phân tích video" / `POST /v1/predict/video` | Phân tích file có sẵn, hậu kiểm | Có test tự động, chưa thử tay |
| D3 | Ask FallGuard và phân tích | `/ask`, `/analytics`, `/event/<id>` | Hỏi đáp và biểu đồ trên dữ liệu thật | Đã chạy |
| D4 | Gọi video một chạm | Nút "Gọi video", trang `/home` | Người chăm sóc gọi vào phòng sau cảnh báo | Đã chạy (camera giả của Edge) |
| E | Telegram | `fallguard telegram discover` / `test` | Lấy chat id, gửi tin thử | `test` đã chạy ngày 01/12/2026, gửi thành công tới 1 chat. Cảnh báo ngã thật (tải video fall-19 lên) đã gửi, chưa xác nhận bên nhận. `discover` và nút bấm trong tin chưa chạy |
| F | Cơ sở dữ liệu | `docker compose up -d`, `fallguard db ...` | Dùng PostgreSQL thay SQLite | Đã chạy |
| G | Quy trình huấn luyện thật | `fallguard data ...`, `train`, `calibrate`, `evaluate` | Huấn luyện lại, đánh giá trên URFD | Chưa chạy lại |
| H | Kiểm thử | `ruff`, `pytest`, các script smoke | Xác nhận không hỏng | Đã chạy |

## 3. Chi tiết từng cách chạy

Quy ước: lệnh dưới dạng PowerShell, chạy ở thư mục gốc dự án. Nếu chưa kích hoạt venv, thay `fallguard` bằng `.\.venv\Scripts\fallguard.exe`.

### 3.0 Lần đầu trên một máy mới

```powershell
.\scripts\bootstrap.ps1                # cài uv và Python 3.12 cục bộ (.tools), tạo .venv từ uv.lock
.\.tools\uv\uv.exe sync --extra dev    # thêm pytest và ruff
.\.venv\Scripts\Activate.ps1
fallguard doctor                       # kiểm tra Python, torch, CUDA, MediaPipe, thư mục, pose model
```

Trên Windows PyTorch lấy từ chỉ mục CUDA 12.8; không có GPU vẫn chạy bằng CPU.

### 3.A Demo offline

```powershell
fallguard demo --epochs 3 --output artifacts\demo
```

Sinh dữ liệu tổng hợp, huấn luyện 3 epoch, đánh giá, ghi `best.pt`, `metrics.json`, `test_metrics.json` vào thư mục đầu ra. Không tải gì từ Internet. Kết quả trên dữ liệu tổng hợp (posture accuracy 0.962, event-level F1 1.000 ngày 30/11) chỉ chứng minh pipeline chạy được, **không** phản ánh độ chính xác thật.
Lưu ý: trên GPU, tiến trình thoát với mã `0xC0000409` sau khi đã ghi đủ file (lỗi có từ trước, xem mục 8). Đánh giá theo file đầu ra, không theo mã thoát.

### 3.B Suy luận trên video

```powershell
fallguard infer video data\raw\urfd\videos\fall-01-cam0.mp4 `
  --checkpoint artifacts\urfd_activity_v1\best.pt `
  --config configs\activity_v1.yaml `
  --urfd-preview `
  --output runtime\results\fall-01.mp4 `
  --events runtime\results\fall-01.json
```

| Tùy chọn | Ý nghĩa |
|---|---|
| `--checkpoint` | Mô hình đã huấn luyện (mặc định ưu tiên `urfd_activity_v1`, rồi `urfd_preview_gru`) |
| `--config` | YAML. **Phải khớp cấu hình lúc huấn luyện** (xem bảng cặp bên dưới) |
| `--urfd-preview` | Video URFD ghép ảnh độ sâu và ảnh màu cạnh nhau; cờ này cắt nửa phải (ảnh màu) |
| `--output` | Video chú thích: trạng thái, tư thế, xác suất ngã, hoạt động |
| `--events` | File JSON: số khung, dòng thời gian, danh sách sự kiện |
| `--max-seconds` | Giới hạn thời lượng xử lý (mặc định 300) |
| `--pose-model` | Đường dẫn model pose `.task` khác |

Có sẵn 70 video URFD ở `data\raw\urfd\videos` (40 sinh hoạt `adl-*`, 30 ngã `fall-*`), và 9 video demo chọn lọc ở `demo_videos\`. Tốc độ đo được: khoảng 37 FPS trên máy này. Lệnh không ghi vào `runtime\fallguard.db` và không gửi Telegram.

**Cặp checkpoint ↔ cấu hình phải khớp:**

| Checkpoint | Cấu hình | Ghi chú |
|---|---|---|
| `artifacts\urfd_preview_gru` | `configs\mvp.yaml` (hoặc `urfd_demo.yaml` cho clip URFD ngắn) | Mô hình gốc, không có đầu hoạt động |
| `artifacts\urfd_activity_v1` | `configs\activity_v1.yaml` | Có đầu hoạt động 6 lớp, cửa sổ 40 khung |
| `artifacts\urfd_activity_v1` | `configs\risk_v1.yaml` | Cùng mô hình, thêm điểm rủi ro, leo thang, giám sát trực tiếp, gọi video |
| `artifacts\urfd_early_w10` | `configs\early_w10.yaml` | Cửa sổ 10 khung, phát hiện sớm, hợp với clip rất ngắn |

CLI dựng bộ đệm và bộ chuyển đổi từ YAML chứ không đọc từ checkpoint, nên chọn sai cặp sẽ cho kết quả sai mà không báo lỗi. Clip dài khoảng 2 giây với mô hình cửa sổ 40 khung chỉ ra 1-2 dự đoán và có thể bỏ sót cú ngã; ví dụ `fall-15`, `fall-28` bị sót, nhưng được bắt khi dùng `early_w10`.

### 3.C Webcam

```powershell
fallguard infer camera --source 0 `
  --checkpoint artifacts\urfd_activity_v1\best.pt --config configs\activity_v1.yaml `
  --camera-id CAM-PHONG-KHACH --person-id BA-NOI --no-telegram
```

`--source` là số thứ tự webcam. `--telegram` / `--no-telegram` quyết định có gửi cảnh báo Telegram hay không. Cửa sổ OpenCV hiển thị video chú thích. Sự kiện được lưu cùng ảnh chụp an toàn vào `runtime\results\snapshots`. Chưa chạy lệnh này lần kiểm thử này; có test tự động với camera giả (`tests/test_cli.py`).

### 3.D Server, dashboard và API

```powershell
$env:FALLGUARD_DATABASE_URL="postgresql+psycopg://fallguard:fallguard_dev_password@127.0.0.1:5432/fallguard"   # bỏ dòng này để dùng SQLite
fallguard serve --config configs\risk_v1.yaml --checkpoint artifacts\urfd_activity_v1\best.pt --open
```

| Tùy chọn | Ý nghĩa |
|---|---|
| `--host`, `--port` | Mặc định `127.0.0.1:8000` (trong YAML `api.host/port`) |
| `--open` | Mở trình duyệt vào dashboard |
| `--pose-model` | Model pose khác |

Telegram theo `.env`: để bật thì **không** đặt gì; để tắt đặt `$env:FALLGUARD_TELEGRAM_ENABLED="false"` trước khi bật server.

**Các trang:**

| Địa chỉ | Chức năng |
|---|---|
| `/` | Dashboard: giám sát trực tiếp, banner cảnh báo, "Đã kiểm tra" / "Cảnh báo giả", danh sách leo thang, lịch sử, gọi video |
| `/ask` | Ask FallGuard (chatbot) |
| `/analytics` | Biểu đồ theo giờ/ngày, mức rủi ro, thời gian phản hồi |
| `/event/<id>` | Dòng thời gian từng sự kiện, điểm rủi ro, lý do |
| `/home` | Thiết bị tại nhà chờ cuộc gọi video |
| `/docs` | OpenAPI tương tác |

**Các endpoint chính (đã đối chiếu với `/openapi.json`):**

| Nhóm | Endpoint |
|---|---|
| Sức khỏe | `GET /health`, `GET /v1/model`, `GET /v1/metrics/summary` |
| Dự đoán | `POST /v1/predict/skeleton`, `POST /v1/predict/video` |
| Sự kiện | `GET /v1/events`, `GET /v1/events/{id}`, `GET /v1/events/{id}/timeline`, `POST /v1/events/{id}/feedback`, `POST /v1/events/{id}/acknowledge` |
| Giám sát trực tiếp | `GET /v1/live/sources`, `POST /v1/live/start`, `POST /v1/live/stop`, `GET /v1/live/status`, `GET /v1/live/frame.jpg`, `GET /v1/live/stream.mjpg` (WebSocket `/v1/live/ws`) |
| Leo thang | `GET /v1/escalations` |
| Chatbot, phân tích | `POST /v1/chat`, `GET /v1/analytics/overview` |
| Gọi video | `GET /v1/calls/status`, `GET /v1/calls/history`, `POST /v1/calls`, `GET/POST /v1/calls/{id}...` |

**D1 — Giám sát trực tiếp.** Trên dashboard bấm Start, chọn nguồn: webcam (số 0) hoặc một video trong `demo_videos\` (9 video, tên như `01_FALL_CONFIRMED_URFD_fall-19.mp4`). Phiên chạy qua đúng pipeline ở mục 1 và đẩy kết quả qua WebSocket và luồng MJPEG. `live.allowed_video_dirs` giới hạn thư mục video được phát lại; đường dẫn lạ, `..` và URL mạng bị chặn trừ khi bật `live.allow_network_sources`. Cú ngã xác nhận từ phiên trực tiếp **sẽ gửi Telegram nếu đang bật** và chạy nhắc leo thang.

**D2 — Tải video lên.** Trên dashboard, chọn file ở biểu mẫu tải lên rồi bấm "Phân tích video", hoặc gọi `POST /v1/predict/video`. Hệ thống nhận MP4/MOV/AVI/MKV/WEBM, tối đa 250 MB (`api.max_upload_mb`). "Tải lên" chỉ là gửi tới server cục bộ, file tạm bị xóa sau khi xử lý; video chú thích, JSON và lịch sử lưu dưới `runtime\`. Cảnh báo từ video tải lên **cố ý không chạy nhắc leo thang** (đây là phân tích offline một clip đã quay). Video demo URFD cần bật cờ crop nửa RGB (tương đương `--urfd-preview`).

**D3 — Ask FallGuard** (xem mục 5.5): mở `/ask`, hoặc

```powershell
$body = @{ message = "Show me all high-risk events today." } | ConvertTo-Json
(Invoke-RestMethod -Uri http://127.0.0.1:8000/v1/chat -Method Post -ContentType "application/json" -Body $body).text
```

Với câu hỏi về một sự kiện cụ thể, thêm `event_id = "<mã sự kiện>"` vào bảng băm. Không dùng `curl` trong PowerShell 5.1: `curl` là bí danh của `Invoke-WebRequest`, và `curl.exe` làm mất dấu nháy kép của JSON. Chữ tiếng Việt hiển thị méo khi dùng `Invoke-RestMethod`; đó là lỗi hiển thị của PowerShell 5.1, dữ liệu vẫn đúng (kiểm tra bằng Python hoặc trên trang `/ask`).

Câu hỏi đã thử và chạy đúng (tiếng Anh và tiếng Việt): sự kiện nguy cơ cao hôm nay; sự kiện chưa được xác nhận; tóm tắt 24 giờ qua; vì sao cảnh báo này được kích hoạt; người có di chuyển trước khi ngã không (hai câu cuối cần mã sự kiện: mở từ trang `/event/<id>`). Câu ngoài phạm vi được từ chối kèm gợi ý.

**D4 — Gọi video.** Mở `/home` trên máy ở phòng được theo dõi và bấm "Bật chuông & sẵn sàng". Khi có cú ngã, người chăm sóc bấm "Gọi video" trên banner. Hệ thống **không tự gọi**: cuộc gọi luôn do người chăm sóc bấm, và không có gọi điện thoại thường hay SMS. Nút gọi video trong tin Telegram chỉ xuất hiện khi đặt `FALLGUARD_PUBLIC_URL` là một địa chỉ **https công khai** (Telegram yêu cầu nút URL là https); nếu chưa đặt, chỉ gọi được từ dashboard trên máy chạy server. Máy tại nhà đổ chuông; **camera và micro chỉ bật sau khi người ở nhà bấm Trả lời**. Một cuộc gọi bị nhỡ hoặc từ chối không bao giờ dừng việc leo thang. Ngoài `localhost`, `getUserMedia` cần https. Mặc định không dùng STUN (không để bên thứ ba thấy địa chỉ IP); nếu hai đầu khác mạng, bật `calls.stun_urls`, và TURN qua `FALLGUARD_TURN_URL/_USERNAME/_CREDENTIAL`.

### 3.E Telegram

```powershell
fallguard telegram discover    # tìm Chat ID từ tin nhắn gần đây gửi tới bot
fallguard telegram test        # gửi một cảnh báo mẫu an toàn bằng thông tin trong môi trường
```

Điền `.env` (sao chép từ `.env.example`): `FALLGUARD_TELEGRAM_BOT_TOKEN`, `FALLGUARD_TELEGRAM_CHAT_ID` (một chat) hoặc `FALLGUARD_TELEGRAM_CHAT_IDS` (nhiều chat). `FALLGUARD_TELEGRAM_ESCALATION_CHAT_IDS` là danh sách liên hệ dự phòng cho bước leo thang thứ hai. `FALLGUARD_TELEGRAM_POLLING=true` cho phép nút bấm trong tin (xác nhận, báo giả) hoạt động. Xem thêm `docs\telegram-alerts.md` (thu hồi token bị lộ, các lỗi 401/400/409). Kiểm tra đã nạp mà không gửi gì:

```powershell
python -c "from fallguard.notifications.telegram import TelegramNotifier as T; print(T.from_env().enabled)"
```

### 3.F Cơ sở dữ liệu

| Chế độ | Cách bật | Khi nào |
|---|---|---|
| SQLite (mặc định) | Để trống `FALLGUARD_DATABASE_URL` | Chạy nhanh, không cài gì. File `runtime\fallguard.db` |
| PostgreSQL 16 trong Docker | `docker compose up -d`, rồi đặt `FALLGUARD_DATABASE_URL` | Trình diễn, nhiều tiến trình, xem dữ liệu bằng Adminer |
| PostgreSQL nhúng (`pgserver`) | `python scripts\dev_postgres.py` | Máy không có Docker. In ra URL kết nối, dữ liệu ở `runtime\dev-postgres` |

```powershell
docker compose up -d          # fallguard-db (cổng 5432) + fallguard-adminer (http://127.0.0.1:8081)
docker compose ps             # fallguard-db phải healthy
docker compose down           # dừng, giữ dữ liệu
docker compose down -v        # dừng và XÓA toàn bộ dữ liệu
```

Cả hai cổng chỉ mở trên `127.0.0.1`. Mật khẩu mặc định `fallguard_dev_password` chỉ phù hợp máy cá nhân; đổi (và đặt trong `FALLGUARD_DATABASE_URL`) trước khi mở ra ngoài. Chuỗi kết nối: `postgresql+psycopg://fallguard:<mật khẩu>@127.0.0.1:5432/fallguard`. Các biến `FALLGUARD_DB_NAME/_USER/_PASSWORD/_PORT`, `FALLGUARD_ADMINER_PORT` chỉnh container.

| Lệnh | Việc làm |
|---|---|
| `fallguard db init --url <URL>` | Tạo schema (lặp lại an toàn), cho biết những gì đã có |
| `fallguard db status --url <URL>` | Kiểm tra kết nối, in số dòng từng bảng |
| `fallguard db schema > db\schema.sql` | In DDL PostgreSQL sinh từ `fallguard/db/schema.py`. Có test kiểm tra không lệch |
| `fallguard db import-legacy` | Chép sự kiện và cuộc gọi từ file SQLite cũ sang CSDL mới. Chưa chạy |

Kịch bản trợ giúp: `scripts\db_up.ps1` (tự đợi Docker, tạo schema, in cách kết nối; cờ `-Reset`, `-NoLaunch`, `-WaitSeconds`), `scripts\install_docker.ps1` (cần quyền quản trị, có thể phải khởi động lại máy). Cả hai chưa chạy lần kiểm thử này.
Dữ liệu demo: `python scripts\seed_demo_data.py --url <URL> [--events N] [--days N] [--seed N] [--clear]`. Bắt buộc có `--url` để không bao giờ chạm nhầm DB thật; sự kiện có mã `FALL-DEMO-...`, `--clear` chỉ xóa các dòng demo cũ.

### 3.G Quy trình huấn luyện thật (URFD)

```powershell
fallguard data download-urfd --selection full --profile preview --accept-license --no-extract
fallguard data prepare-urfd --source preview           # pose NPZ + manifest + cửa sổ
fallguard data validate
fallguard train --config configs\activity_v1.yaml --data-dir data\processed\urfd_preview --output artifacts\<run>
fallguard calibrate artifacts\<run>\best.pt --validation-data data\processed\urfd_preview --output artifacts\<run>\calibration.json
fallguard evaluate artifacts\<run>\best.pt --data-dir data\processed\urfd_preview --split test --calibration artifacts\<run>\calibration.json
```

- Chia tập theo **cả chuỗi video** (`data/manifest.py`) để không rò rỉ khung. Báo cáo là *cross-sequence*, không phải *cross-subject*.
- `calibrate` chỉ chọn ngưỡng trên tập validation và **từ chối** nguồn dữ liệu có chữ `test` trong tên hay siêu dữ liệu.
- Checkpoint nhúng đặc tả mô hình, `input_size` và toàn bộ cấu hình huấn luyện; `TemporalPredictor.from_checkpoint` dựng lại mô hình từ đó.
- Tải URFD cần chấp nhận giấy phép (`--accept-license`). Chưa chạy lại cả quy trình này lần kiểm thử này.

### 3.H Kiểm thử

```powershell
ruff check .
pytest                                  # toàn bộ, không tải dữ liệu công khai
pytest tests\test_api.py::test_name -q  # một test
pytest -m "not slow"                    # bỏ test chậm (marker: integration, slow)
```

Để chạy test DB trên PostgreSQL Docker thật: `docker compose up -d` rồi `$env:FALLGUARD_TEST_DATABASE_URL="<URL>"`; mỗi test dùng một schema riêng. `tests\conftest.py` tự xóa `FALLGUARD_DATABASE_URL` trong mọi test để test không bị chuyển hướng sang DB thật. Kết quả ngày 30/11: 368 đạt, 2 bỏ qua (kiểm tra khóa ngoại chỉ có ở PostgreSQL).

Test giao diện bằng Edge headless (cổng debug 9222, camera giả) cần một server **riêng** tắt Telegram ở cổng 8010 (các script cố định cổng này), vì chúng tạo cú ngã xác nhận giả:

| Script | Kiểm tra | Kết quả 30/11 |
|---|---|---|
| `scripts\ui_smoke_test.py` | Click dashboard: Start, Stop, "Đã kiểm tra", "Cảnh báo giả", tải lại trang | 36/36 |
| `scripts\call_smoke_test.py` | Cuộc gọi WebRTC thật giữa hai tab Edge | 32/32 (có lúc 1 kiểm tra chập chờn) |
| `scripts\insights_ui_test.py` | Chatbot, biểu đồ, trang sự kiện, đối chiếu số liệu với SQL (cần `FG_DB_URL` và dữ liệu demo) | 34/34 |
| `scripts\evaluate_features.py` | So sánh baseline và cài đặt có ngữ cảnh | Chưa chạy |
| `scripts\call_stress_test.py` | Gọi video dồn dập (cần `calls.ring_timeout_seconds: 8` và `FALLGUARD_CALLS_SECRET` cố định) | 23/23 và 7/7 cho phần khởi động lại server giữa cuộc gọi (chạy ngày 01/12) |

Nếu Edge khởi động thiếu camera giả, test gọi video lỗi 3-5 kiểm tra; kiểm tra bằng `navigator.mediaDevices.enumerateDevices()` (phải có `videoinput:fake_device_0`) và mở lại Edge (thêm `--disable-gpu`).

## 4. Cấu hình

### 4.1 Thứ tự ưu tiên của file cấu hình

1. `--config <file>` trên dòng lệnh
2. Biến `FALLGUARD_CONFIG`
3. `configs\mvp.yaml`
4. Giá trị mặc định trong mã

`.env` ở thư mục gốc được nạp tự động; biến môi trường có sẵn thắng giá trị trong `.env`.

### 4.2 Các file YAML

| File | Dùng cho |
|---|---|
| `mvp.yaml` | Mô hình gốc, mặc định |
| `urfd_demo.yaml` | Clip URFD ngắn với mô hình gốc |
| `activity_v1.yaml` | Mô hình có đầu hoạt động (6 lớp) |
| `risk_v1.yaml` | Bật toàn bộ: `activity_aware`, `escalation`, `live`, `calls` |
| `early_w10.yaml`, `early_w20.yaml` | Cửa sổ 10 hoặc 20 khung cho phát hiện sớm |

### 4.3 Biến môi trường (chỉ tên, không có giá trị; mẫu ở `.env.example`)

| Nhóm | Biến |
|---|---|
| Cấu hình, mô hình | `FALLGUARD_CONFIG`, `FALLGUARD_MODEL_PATH`, `FALLGUARD_POSE_MODEL` |
| Webhook | `FALLGUARD_WEBHOOK_URL`, `FALLGUARD_ALERT_WEBHOOK`, `FALLGUARD_WEBHOOK_SECRET` |
| Tải lên | `FALLGUARD_MAX_UPLOAD_MB` |
| Telegram | `FALLGUARD_TELEGRAM_BOT_TOKEN`, `_CHAT_ID`, `_CHAT_IDS`, `_ENABLED`, `_TIMEOUT_SECONDS`, `_ESCALATION_CHAT_IDS`, `_POLLING` |
| Gọi video, bảo mật | `FALLGUARD_CALLS_SECRET`, `FALLGUARD_API_KEY`, `FALLGUARD_HOME_DEVICE_TOKEN`, `FALLGUARD_PUBLIC_URL`, `FALLGUARD_TURN_URL`, `_TURN_USERNAME`, `_TURN_CREDENTIAL` |
| Cơ sở dữ liệu | `FALLGUARD_DATABASE_URL`, `FALLGUARD_DB_NAME`, `_DB_USER`, `_DB_PASSWORD`, `_DB_PORT`, `FALLGUARD_ADMINER_PORT` |

## 5. Bên trong hệ thống

### 5.1 Máy trạng thái và ngưỡng (giá trị trong `risk_v1.yaml`)

Xác suất ngã được làm mượt bằng EMA (`ema_alpha: 0.40`). Thời lượng tính theo dấu thời gian, không theo số khung.

| Tham số | Giá trị | Ý nghĩa |
|---|---|---|
| `possible_fall_probability` | 0.70 | Vượt ngưỡng này → `POSSIBLE_FALL` |
| `confirm_fall_probability` | 0.86 | Ngưỡng xác suất để xác nhận |
| `possible_fall_min_seconds` | 0.10 | Thời gian tối thiểu ở trạng thái khả nghi |
| `fallen_min_seconds` | 0.50 | Phải nằm tối thiểu bấy lâu trước khi xác nhận |
| `recovery_upright_seconds` | 1.00 | Đứng thẳng lại bấy lâu → `RECOVERED` |
| `cooldown_seconds` | 5.0 | Chống trùng sự kiện |
| `activity_aware` | true | Bối cảnh lành tính (đi, đứng, ngồi, cúi) nâng ngưỡng thêm 0.05 và yêu cầu nằm thêm 1.0 giây khi xác suất hoạt động ≥ 0.60. Không bao giờ chặn cảnh báo |

Luồng trạng thái: `NORMAL → POSSIBLE_FALL → VERIFYING → CONFIRMED_FALL` (hoặc `RECOVERED`). Việc "hồi phục" là quy tắc heuristic (đứng thẳng lại sau cú ngã), không phải điều mô hình được huấn luyện riêng.

### 5.2 Điểm rủi ro

`inference/risk.py` biến bằng chứng xác minh thành điểm 0-100 kèm giải thích tiếng Việt. Ví dụ thật từ một sự kiện demo: 76/100 (HIGH) = xác suất ngã đỉnh +38, nằm liên tục +21, bất động +15, hoạt động nhận diện +9. Điểm và lý do được lưu trong `metadata` của sự kiện (nên DB và API không cần cột mới); mức `risk_level` vẫn theo trạng thái.

### 5.3 Cảnh báo và leo thang

`AlertService` là nơi duy nhất gửi cảnh báo cú ngã xác nhận (Telegram, webhook) và chạy nhắc leo thang. Theo `risk_v1.yaml`:

| Bước | Sau | Gửi tới |
|---|---|---|
| 1 | 60 giây | Liên hệ chính (`primary`) |
| 2 | 180 giây | Liên hệ dự phòng (`secondary`, qua `FALLGUARD_TELEGRAM_ESCALATION_CHAT_IDS`) |

Việc xử lý (qua API, nút Telegram, phản hồi, hoặc người tự đứng dậy) là "ai đến trước thắng" và được lưu ở bảng sự kiện/xác nhận. `notify_on_recovery: true` báo khi người tự hồi phục.

### 5.4 Cơ sở dữ liệu (9 bảng)

`cameras`, `persons`, `events`, `event_acknowledgements`, `event_feedback`, `event_samples`, `escalation_log`, `calls`, `schema_migrations`. Một nguồn định nghĩa (`fallguard/db/schema.py`) cho cả PostgreSQL và SQLite, có ràng buộc CHECK/FK. Mọi thời điểm lưu theo UTC. Telemetry từng khung (`event_samples`, gồm `pose_motion` luôn bật) do giám sát trực tiếp và đường tải video ghi lại. Không bao giờ ghép SQL từ chữ người dùng nhập. SQLite cũ ở `runtime\fallguard.db` được nâng cấp tại chỗ.

### 5.5 Ask FallGuard

Bộ lập kế hoạch dựa trên luật (không phải mô hình ngôn ngữ): nhận diện ý định và tham số, rồi chạy các truy vấn có tham số cố định. Hai ngôn ngữ (Việt, Anh). Biểu đồ và chatbot dùng chung `insights.overview` và `event_timeline` nên số liệu luôn khớp nhau. Mỗi câu trả lời kèm link mở đúng sự kiện.

### 5.6 Gọi video

Báo hiệu qua WebSocket của FastAPI, không có máy chủ media. `CallManager` là máy trạng thái (RINGING/ACTIVE/ENDED/DECLINED/MISSED/CANCELLED/FAILED) lưu ở bảng `calls`; `CallRooms` chỉ chuyển tiếp offer/answer/ice khi cuộc gọi đang ACTIVE. Token ký HMAC theo từng cuộc gọi và vai trò, hoặc theo sự kiện (link trong Telegram). Thao tác của người vận hành cần `X-API-Key` hoặc máy khách loopback; token nằm trong phần fragment của URL.

## 6. Chất lượng mô hình đo được và giới hạn

Số liệu lấy nguyên từ `artifacts\<run>\test_metrics.json` (tập test theo chuỗi video, rất nhỏ):

| Mô hình | Posture accuracy | Cấp sự kiện (cả chuỗi video) | Số chuỗi |
|---|---|---|---|
| `urfd_activity_v1` | 0.878 | 3/3 cú ngã bắt được (recall 1.0), 4 báo động giả, precision 0.429, 0.444 báo động giả/video | 9 |
| `urfd_early_w10` | 0.805 | 4/4 bắt được (recall 1.0), 13 báo động giả, precision 0.235, 1.3 báo động giả/video | 10 |

Cách đọc đúng: cả hai bắt hết số cú ngã trong tập test, nhưng với số mẫu rất nhỏ (3 và 4 cú ngã) và nhiều báo động giả; lớp tư thế "chuyển tiếp" gần như không nhận ra (F1 0.15 với 7 mẫu). Không thể rút kết luận độ chính xác trên người thật hay ngoài URFD từ các con số này.

Suy luận thử ngày 30/11 trên 16 video (`activity_v1`): 6/8 video ngã có báo động, 7/8 video sinh hoạt không báo động (báo động giả ở `adl-30`, cả hai mô hình đều mắc). Đây chỉ là kiểm tra pipeline chạy, không phải đánh giá.

Giới hạn đã biết:
- Chỉ một người, chỉ một camera mỗi phiên, góc nhìn như URFD (camera 0).
- Chưa kiểm tra camera thật trong nhà, nhiều người, thiếu sáng hoặc che khuất.
- Dữ liệu demo trong DB là dữ liệu sinh tự động, không phải sự kiện thật.

## 7. Quyền riêng tư và an toàn

- API **không có xác thực** theo mặc định. Chỉ chạy trong mạng nội bộ; đặt `FALLGUARD_API_KEY` nếu cần các thao tác vận hành từ máy khác.
- `.env` chứa token Telegram thật. Không in, không commit, không chép. `.env.example` chỉ có tên biến. Nếu token từng bị lộ, thu hồi theo `docs\telegram-alerts.md`.
- Mỗi cú ngã xác nhận từ phiên trực tiếp nhắn ảnh chụp tới chat đã cấu hình khi Telegram bật.
- Video tải lên được xử lý cục bộ, file tạm bị xóa sau khi xử lý. Mặc định không có dịch vụ bên thứ ba (STUN để trống).
- `.claude\settings.local.json` là cấu hình riêng của máy; không đưa vào commit.

## 8. Câu hỏi thường gặp

| Hỏi | Đáp |
|---|---|
| Chạy cách nhanh nhất để thấy hệ thống hoạt động? | `docker compose up -d`, đặt `FALLGUARD_DATABASE_URL`, `seed_demo_data.py --url ... --clear`, `fallguard serve --config configs\risk_v1.yaml --checkpoint artifacts\urfd_activity_v1\best.pt --open`, mở `/ask` |
| Muốn thử mà không gửi tin Telegram? | Đặt `$env:FALLGUARD_TELEGRAM_ENABLED="false"` trước khi bật server. Chatbot, biểu đồ, nạp dữ liệu demo luôn không gửi tin |
| Server báo `fallback_model: true`? | Không nạp được checkpoint; hệ thống sẽ không bao giờ báo động. Kiểm tra `--checkpoint` và file `.pt` |
| Kết quả suy luận lạ dù chạy không lỗi? | Kiểm tra cặp checkpoint ↔ YAML ở mục 3.B và có cần `--urfd-preview` không |
| `fallguard demo` thoát mã `0xC0000409`? | Lỗi lúc thoát trên CUDA, có từ trước (cũng xảy ra trên code gốc, hết khi đặt `CUDA_VISIBLE_DEVICES=-1`). Kết quả vẫn ghi đủ. Chưa kiểm tra `train`, `serve` có bị tương tự không |
| Chatbot "vì sao" lẫn tiếng Việt và tiếng Anh? | Nhãn yếu tố rủi ro lưu sẵn bằng tiếng Việt, ghi chú xác minh bằng tiếng Anh. Chưa sửa |
| PowerShell hiện chữ Việt méo khi gọi API? | Chỉ là lỗi hiển thị của PowerShell 5.1. Xem kết quả bằng Python (đặt `sys.stdout.reconfigure(encoding="utf-8")`) hoặc trên trang `/ask` |
| `pytest` lỗi chỉ khi tôi đã đặt `FALLGUARD_DATABASE_URL`? | Đã sửa bằng `tests\conftest.py`; nếu còn gặp, kiểm tra test có tự đặt biến này không |
| Tài liệu demo cũ `00_demo_guide_vi.md` chạy sai? | Nó dùng `infer-video` và đường dẫn `.avi` không tồn tại. Dùng các lệnh trong tài liệu này |

Tài liệu liên quan: `09_verification_report_vi.md` (kết quả kiểm thử), `10_huong_dan_chay_vi.md` (chạy nhanh), `11_theo_doi_vi.md` (theo dõi tiến độ), `08_database_chat_vi.md`, `07_video_call_vi.md`, `06_feature_upgrade_report_vi.md`, `docs\architecture.md`, `docs\telegram-alerts.md`, `demo_videos\README.md`.
