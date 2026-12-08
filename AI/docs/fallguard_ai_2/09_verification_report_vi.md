# 09 — Báo cáo kiểm thử toàn bộ dự án và cách thực hiện

Ngày kiểm thử: 2026-11-30. Máy: Windows 11, RTX 3050 6GB, Docker engine 29.9.3, Python 3.12.13.
Mọi con số dưới đây lấy từ lần chạy thật trong phiên làm việc, không có số nào được suy đoán.

## 1. Kết quả tóm tắt

| Hạng mục | Kết quả |
|---|---|
| `ruff check .` | Sạch (trước đó có 14 lỗi lint, đã sửa) |
| `pytest` (SQLite + pgserver + PostgreSQL 16 trong Docker) | 368 đạt, 2 bỏ qua, 0 lỗi |
| `fallguard doctor` | Mọi mục PASS |
| `fallguard demo --epochs 3` | Chạy xong, posture accuracy 0.962, event-level F1 1.000 (dữ liệu synthetic) |
| Test giao diện dashboard (Edge headless) | 36/36 |
| Test cuộc gọi video WebRTC | 32/32 (sau khi sửa môi trường Edge, xem mục 4) |
| Test Ask FallGuard, biểu đồ, số liệu so với SQL | 34/34 |
| Chatbot với câu hỏi thật | Số liệu khớp SQL trong Docker DB |

2 test bị bỏ qua là kiểm tra foreign key chỉ áp dụng cho PostgreSQL (`tests/test_db_store.py:239`).

## 2. Cách chạy lại

Shell của Claude Code không kích hoạt venv, nên gọi công cụ trực tiếp từ `.venv\Scripts`.

```powershell
docker compose up -d                       # PostgreSQL 16 + Adminer (http://127.0.0.1:8081)
$env:FALLGUARD_TEST_DATABASE_URL="postgresql+psycopg://fallguard:fallguard_dev_password@127.0.0.1:5432/fallguard"
.\.venv\Scripts\ruff.exe check .
.\.venv\Scripts\pytest.exe                 # toàn bộ test, gồm cả PostgreSQL Docker
.\.venv\Scripts\fallguard.exe doctor
```

Chạy server với Docker DB (tắt Telegram vì `.env` chứa token thật):

```powershell
$env:FALLGUARD_TELEGRAM_ENABLED="false"
$env:FALLGUARD_DATABASE_URL="postgresql+psycopg://fallguard:fallguard_dev_password@127.0.0.1:5432/fallguard"
.\.venv\Scripts\fallguard.exe serve --config <config có runtime_dir tạm> --checkpoint artifacts/urfd_activity_v1/best.pt --port 8010
```

Nạp dữ liệu demo cho biểu đồ và chatbot (bắt buộc có `--url`):

```powershell
.\.venv\Scripts\python.exe scripts\seed_demo_data.py --url <URL DB> --clear
```

Các test giao diện cần Edge headless với cổng debug 9222 và camera giả (xem docstring trong `scripts/`):
`ui_smoke_test.py`, `call_smoke_test.py`, `insights_ui_test.py` (cái cuối cần `FG_DB_URL` và DB đã nạp dữ liệu).

## 3. Cách mình (Claude) làm việc, theo từng bước

1. **Kiểm tra môi trường trước khi chạy.** Sau mỗi lần khởi động lại, mình kiểm tra Docker (`docker version`), rồi `docker compose up -d` và liệt kê bảng bằng `psql`. Không giả định mọi thứ còn chạy.
2. **Chạy bộ kiểm tra rẻ trước, đắt sau.** Thứ tự: lint và so khớp schema, rồi `pytest` đầy đủ, rồi `doctor` và `demo`, cuối cùng mới là server và test giao diện.
3. **Đo trên hệ thống thật.** Test DB chạy trên PostgreSQL Docker thật qua `FALLGUARD_TEST_DATABASE_URL`, không chỉ trên `pgserver`. Chatbot được hỏi qua API `/v1/chat` rồi so với câu SQL viết tay trong Docker DB.
4. **Cô lập môi trường test.** Server test dùng bản sao config có `runtime_dir` tạm và `FALLGUARD_TELEGRAM_ENABLED=false`, nên không gửi tin nhắn Telegram thật và không đụng `runtime/fallguard.db`.
5. **Khi có lỗi, tìm nguyên nhân thay vì chạy lại cho tới khi xanh.**
   - Lỗi lint: sửa thật từng lỗi (xóa biến thừa, đổi `Exception` thành `ValidationError`).
   - Exit code `0xC0000409` của `demo`: thử chạy CPU, thử trên code gốc `HEAD` bằng `git stash`, để xác định đây là lỗi có từ trước và chỉ xảy ra trên CUDA.
   - Lỗi gọi video: chụp ảnh màn hình, đọc `call.js`, rồi viết script nhỏ gọi `enumerateDevices` và `getUserMedia` trong Edge để thấy camera giả bị thiếu.
6. **Dọn dữ liệu có chủ đích.** Chỉ xóa dữ liệu do test tạo ra (kiểm tra trước rằng DB trống lúc bắt đầu), giữ lại 24 sự kiện `FALL-DEMO-*`.
7. **Ghi lại điều đã học vào `CLAUDE.md`** để lần sau không phải tự mò lại.

## 4. Các vấn đề phát hiện

| Vấn đề | Nguyên nhân | Trạng thái |
|---|---|---|
| 14 lỗi `ruff` | Test phase 1-2 và `timing_analysis.py` | Đã sửa |
| `fallguard demo` thoát với mã `0xC0000409` | Có từ trước, chỉ xảy ra trên CUDA (CPU thoát bình thường, code gốc cũng bị). Nghi crash khi giải phóng CUDA lúc thoát, chưa xác minh | Chưa sửa. Kết quả vẫn ghi đủ, chưa kiểm tra `train`/`serve` có bị tương tự |
| Test gọi video lỗi 3-5 trên 32 kiểm tra | Edge headless khởi động thiếu camera giả, `getUserMedia` lỗi `NotFoundError`, `call.js` tự chuyển sang chỉ âm thanh | Lỗi môi trường test, khởi động lại Edge là hết. Đã ghi vào `CLAUDE.md` |
| Câu trả lời chatbot lẫn ngôn ngữ | Nhãn yếu tố rủi ro lưu sẵn bằng tiếng Việt, ghi chú xác minh bằng tiếng Anh | Chưa sửa |

## 5. Suy luận thật trên video URFD (lần chạy đầu-cuối ngày 30/11)

Lệnh: `fallguard infer video <mp4> --checkpoint artifacts/urfd_activity_v1/best.pt --config configs/activity_v1.yaml --urfd-preview --output <thư mục tạm>`. Telegram tắt. Mẫu nhỏ (16 video), chỉ để kiểm tra pipeline chạy được, không dùng làm số liệu báo cáo mô hình.

| Nhóm | Mẫu | Kết quả |
|---|---|---|
| Video ngã (fall-01, 03, 05, 07, 10, 15, 20, 28) | 8 | 6 video có sự kiện `CONFIRMED_FALL` |
| Video sinh hoạt (adl-01, 05, 10, 15, 20, 25, 30, 40) | 8 | 7 video không báo động, 1 báo động giả (adl-30) |

- fall-15 và fall-28 chỉ dài khoảng 2,2-2,4 giây nên mô hình cửa sổ 40 khung chỉ ra được 1-2 dự đoán và không báo động. Chạy lại với `artifacts/urfd_early_w10` + `configs/early_w10.yaml` thì cả hai đều có 1 sự kiện.
- adl-30 vẫn bị báo động giả với cả hai mô hình (activity_v1 và early_w10).
- Tốc độ xử lý khoảng 37 FPS trên máy này. Lệnh không ghi vào `runtime/fallguard.db`.

Pytest nay cũng đạt 368 ngay cả khi shell đang đặt `FALLGUARD_DATABASE_URL`, nhờ `tests/conftest.py` xóa biến này trong mọi test. Trước đó một test CLI ghi nhầm một dòng vào PostgreSQL thật và bị lỗi.

## 6. Giới hạn của kiểm thử này

- Kết quả `demo` dùng dữ liệu synthetic, không phải số liệu trên URFD, nên không dùng để báo cáo độ chính xác của mô hình.
- Dữ liệu chatbot khi thử là dữ liệu demo do `seed_demo_data.py` sinh ra, không phải sự kiện từ camera thật.
- Test gọi video dùng camera và micro giả của Edge, nên chưa kiểm tra thiết bị thật hay mạng ngoài localhost (cần https).
- Chưa chạy lại `train`, `calibrate`, `evaluate` trên URFD thật trong phiên này.
