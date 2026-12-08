# 10 — Mô tả hệ thống và hướng dẫn chạy FallGuard AI

> FallGuard AI là một nguyên mẫu nghiên cứu (capstone) phát hiện té ngã từ camera, không phải thiết bị y tế.
> Các lệnh dưới đây đã được chạy thật ngày 30/11/2026 trên Windows 11, trừ những chỗ có ghi "chưa chạy trong lần kiểm thử này".

## 1. Hệ thống làm gì

Luồng xử lý, từ video đến cảnh báo:

```
Camera / video
  → MediaPipe pose (1 người)
  → đặc trưng khung xương chuẩn hóa (239 đặc trưng mỗi khung, 20 FPS)
  → mô hình thời gian nhân quả (GRU / LSTM / TCN): tư thế, xác suất ngã, hoạt động
  → máy trạng thái: NORMAL → POSSIBLE_FALL → VERIFYING → CONFIRMED_FALL (hoặc RECOVERED)
  → điểm rủi ro 0-100 kèm giải thích
  → FastAPI + PostgreSQL/SQLite → Telegram, nhắc leo thang, cuộc gọi video, dashboard
```

Các thành phần người dùng thấy:

| Trang | Địa chỉ | Việc làm được |
|---|---|---|
| Tổng quan | `/` | Chạy giám sát trực tiếp, xem cảnh báo, bấm "Đã kiểm tra" hoặc "Cảnh báo giả", gọi video |
| Hỏi FallGuard | `/ask` | Chatbot hỏi đáp trên dữ liệu thật, trả lời kèm link mở đúng sự kiện và biểu đồ |
| Phân tích | `/analytics` | Biểu đồ số sự kiện, mức rủi ro, thời gian phản hồi |
| Chi tiết sự kiện | `/event/<id>` | Dòng thời gian, điểm rủi ro, lý do cảnh báo |
| Thiết bị tại nhà | `/home` | Máy trong phòng chờ cuộc gọi video, chỉ bật camera sau khi người ở nhà bấm Trả lời |
| API | `/docs` | Tài liệu OpenAPI tương tác |

Những điều cần nhớ về thiết kế:
- Chỉ theo dõi một người (`num_poses=1`). `camera_id` và `person_id` chỉ là nhãn, không phải theo dõi.
- Suy luận chỉ dùng khung đã qua, không dùng khung tương lai.
- Hoạt động nhận diện (đi, ngồi, cúi...) chỉ để hiển thị và nâng ngưỡng xác nhận. Nó không bao giờ chặn một cảnh báo.
- Ask FallGuard dựa trên luật, không phải mô hình ngôn ngữ. Nó chọn truy vấn có sẵn rồi điền tham số, không tự viết SQL từ câu hỏi.
- Cảnh báo từ video tải lên cố ý không chạy nhắc leo thang (đây là phân tích offline).

## 2. Chuẩn bị lần đầu

Cần: Windows 10/11, PowerShell, Docker Desktop (nếu muốn dùng PostgreSQL). GPU NVIDIA là tùy chọn, CPU vẫn chạy được.

```powershell
cd C:\Users\Admin\Downloads\C2.SE_Capston2
.\scripts\bootstrap.ps1                # cài uv, Python 3.12 và tạo .venv từ uv.lock
.\.tools\uv\uv.exe sync --extra dev    # có pytest và ruff
.\.venv\Scripts\Activate.ps1
fallguard doctor                       # mọi dòng phải PASS
```

Nếu không kích hoạt venv (ví dụ trong công cụ tự động), gọi trực tiếp: `.\.venv\Scripts\fallguard.exe`, `pytest.exe`, `ruff.exe`.

Telegram: sao chép `.env.example` thành `.env` và điền token, chat id. Không đưa `.env` lên Git và không in nội dung ra màn hình.

## 3. Chạy cơ sở dữ liệu

Có hai lựa chọn. Nếu để trống `FALLGUARD_DATABASE_URL`, hệ thống dùng file SQLite `runtime/fallguard.db`, không cần cài gì.

**PostgreSQL 16 bằng Docker (khuyên dùng để trình diễn):**

```powershell
docker compose up -d
```

Lệnh này bật hai container: `fallguard-db` (PostgreSQL, cổng 5432) và `fallguard-adminer` (giao diện xem dữ liệu, http://127.0.0.1:8081, System là PostgreSQL, Server là `db`, user `fallguard`, password `fallguard_dev_password`). Schema (9 bảng) được tạo tự động ở lần chạy đầu. Cả hai cổng chỉ mở trên `127.0.0.1`.

Chuỗi kết nối:

```
postgresql+psycopg://fallguard:fallguard_dev_password@127.0.0.1:5432/fallguard
```

Kiểm tra: `fallguard db status --url <chuỗi kết nối>`. Chưa có Docker: `scripts\install_docker.ps1` (cần quyền quản trị, có thể phải khởi động lại máy). Cũng có `scripts\db_up.ps1` tự đợi Docker sẵn sàng (chưa chạy trong lần kiểm thử này) và `scripts\dev_postgres.py` chạy PostgreSQL không cần Docker.

Dừng và xóa: `docker compose down` giữ dữ liệu, `docker compose down -v` xóa toàn bộ dữ liệu.

Đổi mật khẩu trước khi mở cổng ra ngoài máy.

## 4. Chạy hệ thống

Chạy bình thường: **để Telegram bật**. `.env` đã có token và chat id, nên không cần đặt gì thêm. Mỗi cú ngã được xác nhận (`CONFIRMED_FALL`) sẽ nhắn ảnh chụp tới chat đã cấu hình, và các bước nhắc leo thang chạy theo `configs/risk_v1.yaml`.

```powershell
$env:FALLGUARD_DATABASE_URL="postgresql+psycopg://fallguard:fallguard_dev_password@127.0.0.1:5432/fallguard"
fallguard serve --config configs/risk_v1.yaml --checkpoint artifacts/urfd_activity_v1/best.pt --open
```

Mặc định server chạy ở http://127.0.0.1:8000/. Thêm `--port 8010` nếu cần cổng khác. Nếu không đặt `FALLGUARD_DATABASE_URL` thì dùng SQLite.

Chatbot, biểu đồ, nạp dữ liệu demo và mở các trang không gửi tin Telegram. Tin chỉ được gửi khi có cú ngã xác nhận thật từ giám sát trực tiếp (nút Start trên dashboard, webcam hoặc video demo), hoặc khi bạn bấm gửi thử.

Kiểm tra Telegram đã nạp chưa, không gửi gì: `python -c "from fallguard.notifications.telegram import TelegramNotifier as T; print(T.from_env().enabled)"`. Gửi một tin thử an toàn: `fallguard telegram test`.

**Chỉ tắt Telegram** (`$env:FALLGUARD_TELEGRAM_ENABLED="false"` trước khi bật server) khi chạy các test giao diện `ui_smoke_test.py` và `call_smoke_test.py`, vì chúng cố ý tạo nhiều cú ngã xác nhận giả và sẽ nhắn thật vào chat của bạn.

Nạp dữ liệu demo để biểu đồ và chatbot có gì để hiển thị (bắt buộc truyền `--url`, thêm `--clear` để thay các dòng demo cũ):

```powershell
python scripts\seed_demo_data.py --url postgresql+psycopg://fallguard:fallguard_dev_password@127.0.0.1:5432/fallguard --clear
```

Các sự kiện demo có mã `FALL-DEMO-...`, dễ nhận ra và dễ xóa.

Thử chatbot: mở `/ask` hoặc gọi API:

```powershell
$body = @{ message = "Show me all high-risk events today." } | ConvertTo-Json
(Invoke-RestMethod -Uri http://127.0.0.1:8000/v1/chat -Method Post -ContentType "application/json" -Body $body).text
```

Không dùng `curl` trong PowerShell 5.1: nó là bí danh của `Invoke-WebRequest`, và `curl.exe` làm mất dấu nháy kép của JSON.

Các câu hỏi đã thử và chạy đúng: "Show me all high-risk events today", "Which event has not been acknowledged?", "Summarize the last 24 hours", "Why was this alert triggered?" và "Was the person moving before the fall?" (hai câu cuối cần mã sự kiện, mở từ trang `/event/<id>`). Có cả câu tiếng Việt tương ứng.

### Cặp checkpoint và cấu hình phải khớp

Cấu hình (`window_size`, `stride`, `features`) phải trùng với cấu hình lúc huấn luyện, vì CLI dựng bộ đệm từ YAML chứ không đọc từ checkpoint.

| Checkpoint | Cấu hình |
|---|---|
| `artifacts/urfd_preview_gru` | `configs/mvp.yaml` (hoặc `urfd_demo.yaml` cho clip URFD ngắn) |
| `artifacts/urfd_activity_v1` | `configs/activity_v1.yaml`, hoặc `configs/risk_v1.yaml` khi cần điểm rủi ro, leo thang, giám sát trực tiếp |
| `artifacts/urfd_early_w10` | `configs/early_w10.yaml` (phát hiện sớm, hợp với clip rất ngắn) |

## 5. Chạy suy luận trên video hoặc camera

```powershell
# Video URFD (đã có sẵn 70 video trong data\raw\urfd\videos)
fallguard infer video data\raw\urfd\videos\fall-01-cam0.mp4 `
  --checkpoint artifacts\urfd_activity_v1\best.pt --config configs\activity_v1.yaml `
  --urfd-preview --output runtime\results\fall-01.mp4 --events runtime\results\fall-01.json

# Webcam
fallguard infer camera --source 0 --checkpoint artifacts\urfd_activity_v1\best.pt
```

`--urfd-preview` cần cho video URFD vì file ghép ảnh độ sâu và ảnh màu cạnh nhau, và hệ thống cắt nửa phải (ảnh màu). Video hiển thị trạng thái, tư thế, xác suất ngã và hoạt động. Lệnh `infer video` không ghi vào `runtime/fallguard.db`.

Với clip dài khoảng 2 giây, dùng `artifacts\urfd_early_w10\best.pt` và `configs\early_w10.yaml`. Mô hình cửa sổ 40 khung chỉ ra 1-2 dự đoán trên clip ngắn như vậy và có thể bỏ sót cú ngã.

## 6. Kiểm tra mọi thứ chạy tốt

```powershell
docker compose up -d
$env:FALLGUARD_TEST_DATABASE_URL="postgresql+psycopg://fallguard:fallguard_dev_password@127.0.0.1:5432/fallguard"
ruff check .
pytest
fallguard doctor
```

Kết quả ngày 30/11/2026: `ruff` sạch, `pytest` 368 đạt và 2 bỏ qua (kiểm tra khóa ngoại chỉ có ở PostgreSQL), `doctor` tất cả PASS. Bỏ `FALLGUARD_TEST_DATABASE_URL` thì test dùng PostgreSQL nhúng `pgserver`, không cần Docker.

Test giao diện bằng Edge headless (cần một server riêng chạy với Telegram tắt ở cổng 8010, Edge mở cổng debug 9222 và camera giả; các script cố định cổng 8010, nên không đụng server dùng thật ở cổng 8000):

```powershell
msedge --headless=new --remote-debugging-port=9222 --user-data-dir=<thư mục tạm> `
  --use-fake-device-for-media-stream --use-fake-ui-for-media-stream `
  --autoplay-policy=no-user-gesture-required --disable-gpu about:blank
python scripts\ui_smoke_test.py shot.png            # dashboard: 36 kiểm tra
python scripts\call_smoke_test.py shot.png          # cuộc gọi video: 32 kiểm tra
$env:FG_DB_URL="<chuỗi kết nối>"; python scripts\insights_ui_test.py shots   # chatbot, biểu đồ: 34 kiểm tra (cần dữ liệu demo)
```

Các script này tạo sự kiện thật, nên chỉ chạy với server tắt Telegram và dùng bản sao cấu hình có `paths.runtime_dir` tạm. Dọn dữ liệu sau khi chạy.

## 7. Xử lý sự cố

| Triệu chứng | Nguyên nhân và cách xử lý |
|---|---|
| `fallguard`, `pytest`, `ruff` "không được nhận ra" | Chưa kích hoạt venv. Chạy `.\.venv\Scripts\Activate.ps1` hoặc gọi trực tiếp `.\.venv\Scripts\<tên>.exe` |
| `docker compose` báo engine chưa chạy | Mở Docker Desktop và đợi sẵn sàng, rồi chạy lại. Lần đầu có thể cần khởi động lại máy |
| `fallguard db status` đòi `--url` | Chưa đặt `FALLGUARD_DATABASE_URL`. Đặt biến hoặc truyền `--url` |
| `seed_demo_data.py` báo thiếu `--url` | Script cố ý yêu cầu URL tường minh để không đụng nhầm DB thật |
| Test gọi video lỗi 3-5 kiểm tra (không có video từ xa) | Edge khởi động thiếu camera giả. Kiểm tra `enumerateDevices()` có `videoinput:fake_device_0`, nếu không thì tắt Edge và mở lại (thêm `--disable-gpu`) |
| Kiểm tra "Đã kiểm tra trong cuộc gọi" thỉnh thoảng lỗi | Chập chờn, chưa rõ nguyên nhân. Chạy lại trước khi nghi ngờ code |
| `insights_ui_test.py` chết với `StopIteration` | Chưa nạp dữ liệu demo |
| `fallguard demo` thoát với mã `0xC0000409` | Lỗi có từ trước khi thoát trên CUDA, kết quả vẫn ghi đủ. Đặt `CUDA_VISIBLE_DEVICES=-1` thì thoát bình thường |
| Chữ tiếng Việt bị méo trong PowerShell 5.1 khi gọi API | Chỉ là lỗi hiển thị của PowerShell 5.1. Xem kết quả trên trang `/ask` hoặc bằng Python |
| Camera trình duyệt không bật khi vào bằng địa chỉ mạng | `getUserMedia` cần https ngoài `localhost` |

## 8. Hệ thống đã ổn định chưa

Những gì đã kiểm chứng:
- Hạ tầng, DB, schema, lint, toàn bộ test, chatbot và biểu đồ chạy đúng trên PostgreSQL 16 thật, kể cả sau hai lần khởi động lại máy.
- Số liệu chatbot khớp với truy vấn SQL viết tay.
- Suy luận trên 16 video URFD (mẫu nhỏ): 6 trên 8 video ngã được báo động, 7 trên 8 video sinh hoạt không báo động. Với clip ngắn dùng cấu hình `early_w10` thì bắt được cả hai video bị sót. Một video sinh hoạt (`adl-30`) vẫn bị báo động giả ở cả hai mô hình.

Những gì chưa ổn hoặc chưa kiểm tra:
- Test gọi video và dashboard đã đạt 32/32 và 36/36 nhiều lần, nhưng một kiểm tra của test gọi video có lúc lỗi rồi tự hết, chưa rõ nguyên nhân.
- Câu trả lời của chatbot "vì sao" lẫn tiếng Việt và tiếng Anh.
- Chưa chạy lại `train`, `calibrate`, `evaluate` trên URFD thật và chưa thử camera thật trong lần kiểm thử này.
- Telegram: lệnh `fallguard telegram test` gửi thành công tới 1 chat (01/12/2026). Một cảnh báo ngã thật đã gửi khi tải video fall-19 lên, log không báo lỗi nhưng chưa xác nhận bên nhận đã thấy tin. Các nút bấm trong tin (Đã kiểm tra, Gọi video) và tin nhắc leo thang chưa được thử tay.
- API không có xác thực, nên không mở ra ngoài mạng nội bộ. Cuộc gọi video ngoài `localhost` cần https.
- Đây là nguyên mẫu nghiên cứu. Các số liệu ở trên là mẫu nhỏ, không dùng để khẳng định độ chính xác của mô hình, và báo cáo kết quả phải ghi là đánh giá theo cả chuỗi video (cross-sequence), không phải theo người (cross-subject).

Xem thêm: `09_verification_report_vi.md` (báo cáo kiểm thử chi tiết), `08_database_chat_vi.md` (DB và Ask FallGuard), `07_video_call_vi.md` (cuộc gọi video), `06_feature_upgrade_report_vi.md` (điểm rủi ro và leo thang).
