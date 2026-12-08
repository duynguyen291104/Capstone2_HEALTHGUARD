# 11 — Tài liệu theo dõi: tiến độ công việc và hệ thống đang chạy

Cập nhật lần cuối: 30/11/2026. Các giá trị "bình thường" ở mục 3 là số đo thật hôm đó, trên server cổng 8000 với 24 sự kiện demo `FALL-DEMO-*`. Số của bạn sẽ khác khi có dữ liệu thật.

## 1. Tình trạng nhanh

| Hạng mục | Tình trạng | Ghi chú |
|---|---|---|
| Docker và PostgreSQL 16 | Đang chạy, healthy | 9 bảng, schema khớp `db/schema.sql` |
| Server FallGuard | Đang chạy ở cổng 8000, Telegram bật | `/health` trả `status: ok` |
| `ruff` | Sạch | |
| `pytest` | 368 đạt, 2 bỏ qua, 0 lỗi | 2 bỏ qua là kiểm tra khóa ngoại chỉ có ở PostgreSQL |
| Chatbot Ask FallGuard | Chạy đúng | Số liệu khớp SQL |
| Test giao diện | Đạt, riêng gọi video có lúc chập chờn | Xem mục 2.3 |
| Telegram | Đã nạp, 1 chat nhận tin | Chưa gửi tin thử thật trong lần kiểm thử này |

## 2. Theo dõi công việc

### 2.1 Đã xong

| Việc | Bằng chứng |
|---|---|
| Thiết kế DB 9 bảng cho PostgreSQL và SQLite từ một nguồn | `fallguard/db/schema.py`, commit `371d0aa` |
| Docker Compose (PostgreSQL 16 + Adminer) | `docker-compose.yml`, chạy thật ngày 30/11 |
| Ask FallGuard, trang `/analytics`, `/event/<id>`, biểu đồ, giao diện dùng chung | commit `371d0aa`, test 34/34 |
| Sửa 14 lỗi lint | commit `970f7fe` |
| Cô lập test khỏi `FALLGUARD_DATABASE_URL` thật | `tests/conftest.py`, commit `970f7fe` |
| Báo cáo kiểm thử | `09_verification_report_vi.md`, commit `970f7fe` |
| Kiểm thử đầu-cuối trên PostgreSQL Docker, suy luận trên 16 video | `09_verification_report_vi.md` mục 5 |

### 2.2 Chưa commit

| File | Nội dung |
|---|---|
| `docs/fallguard_ai_2/10_huong_dan_chay_vi.md` | Mô tả và hướng dẫn chạy |
| `docs/fallguard_ai_2/11_theo_doi_vi.md` | Tài liệu này |
| `CLAUDE.md` | Ghi chú Telegram bật khi chạy bình thường |
| `.claude/settings.local.json` | Cấu hình riêng của máy, cố ý không đưa vào commit |

### 2.3 Còn tồn tại, theo mức ưu tiên

| # | Vấn đề | Ảnh hưởng | Gợi ý bước tiếp |
|---|---|---|---|
| 1 | Chưa gửi tin Telegram thử thật | Chưa biết cảnh báo tới được điện thoại | Chạy `fallguard telegram test` |
| 2 | Chưa chạy lại `train`, `calibrate`, `evaluate` trên URFD thật | Chưa có số liệu mô hình mới từ lần chạy này | Chạy theo quy trình trong `CLAUDE.md` |
| 3 | Chatbot lẫn ngôn ngữ ở câu "vì sao" (nhãn rủi ro tiếng Việt, ghi chú xác minh tiếng Anh) | Câu trả lời khó đọc | Thêm bảng dịch nhãn ở `inference/risk.py` hoặc ở chatbot |
| 4 | Test gọi video chập chờn một kiểm tra ("Đã kiểm tra" trong cuộc gọi) | Test có lúc đỏ dù server làm đúng | Tìm nguyên nhân gốc, nghi liên quan banner chỉ theo sự kiện mới nhất (`resolveBanner` trong `app.js`), chưa xác minh |
| 5 | `fallguard demo` trên CUDA thoát với mã `0xC0000409` | Script tự động đọc exit code sẽ tưởng là lỗi. Kết quả vẫn ghi đủ | Điều tra lúc giải phóng CUDA, thử `train` và `serve` có bị không |
| 6 | `00_demo_guide_vi.md` có lệnh sai (`infer-video`, đường dẫn `.avi`) | Người làm theo sẽ gặp lỗi | Sửa theo `10_huong_dan_chay_vi.md` mục 5 |
| 7 | 1 báo động giả trong 8 video sinh hoạt (`adl-30`), và mô hình w=40 bỏ sót clip ngắn | Chất lượng mô hình | Cần đánh giá trên tập test đầy đủ trước khi kết luận |
| 8 | API không có xác thực, gọi video ngoài `localhost` cần https | Không an toàn nếu mở ra mạng | Chỉ chạy trong mạng nội bộ, đặt `FALLGUARD_API_KEY` |

## 3. Theo dõi hệ thống đang chạy

Thay `8000` bằng cổng bạn dùng. Các lệnh dưới dạng PowerShell.

| Muốn biết | Cách xem | Bình thường trông thế nào |
|---|---|---|
| Server còn sống, DB nối được, model sẵn sàng | `Invoke-RestMethod http://127.0.0.1:8000/health` | `status: ok`, `model_ready: true`, `fallback_model: false`, `database: ok`, `database_backend: postgresql` |
| Có đang chạy mô hình dự phòng (không bao giờ báo động) không | Trường `fallback_model` của `/health`, hoặc trường `fallback` của `/v1/model` | `false`. Nếu `true` thì không có cảnh báo nào được gửi |
| Tổng số sự kiện, nguy cơ cao, báo động giả | `/v1/metrics/summary` | Hôm 30/11: 24 sự kiện, 8 nguy cơ cao, 10 tự hồi phục, 6 báo động giả |
| Phiên giám sát trực tiếp | `/v1/live/status` | Khi nghỉ: `state: idle`, `running: false` |
| Cảnh báo đang chờ xử lý và các bước leo thang | `/v1/escalations` | `active: []`. Bước cấu hình: sau 60 giây liên hệ chính, sau 180 giây liên hệ dự phòng |
| Sự kiện mới nhất | `/v1/events?limit=5` hoặc trang `/analytics` | Mỗi sự kiện có `state`, `risk_level`, `risk_score` |
| Cuộc gọi video | `/v1/calls/status` | `devices_online` là số máy tại nhà đang chờ. `0` nghĩa là chưa mở trang `/home` |
| Số dòng mỗi bảng | `fallguard db status --url <chuỗi kết nối>` | 9 bảng, `schema_migrations` có 1 dòng |
| Container DB | `docker compose ps` | `fallguard-db` ở trạng thái `healthy` |
| Xem dữ liệu bằng giao diện | http://127.0.0.1:8081 | Đăng nhập Adminer theo `10_huong_dan_chay_vi.md` mục 3 |
| Đồ thị và hỏi đáp | `/analytics`, `/ask` | Số liệu chatbot và biểu đồ luôn khớp nhau |
| Telegram đã nạp chưa | `python -c "from fallguard.notifications.telegram import TelegramNotifier as T; print(T.from_env().enabled)"` | `True`. Lệnh này không gửi tin |

Truy vấn nhanh trực tiếp DB (chỉ đọc):

```powershell
# 10 sự kiện mới nhất chưa ai xử lý
docker exec fallguard-db psql -U fallguard -d fallguard -c "select e.event_id, e.risk_level, e.created_at from events e left join event_acknowledgements a on a.event_id=e.event_id where a.event_id is null and e.state='CONFIRMED_FALL' order by e.created_at desc limit 10"
```

Log của server: nếu bạn bật server trong một cửa sổ terminal, log hiện ngay ở đó (dòng `INFO: ... 200 OK` là bình thường). Nếu chạy ngầm thì chuyển hướng ra file, ví dụ `-RedirectStandardError server.err`. Dòng `ConnectionResetError ... WinError 10054` trong log là ồn của Windows khi trình duyệt đóng luồng video, không phải lỗi dịch vụ.

## 4. Danh sách kiểm tra trước khi trình diễn

1. Mở Docker Desktop và đợi sẵn sàng, rồi `docker compose up -d`. `docker compose ps` phải thấy `healthy`.
2. Đặt `FALLGUARD_DATABASE_URL`, bật server (`10_huong_dan_chay_vi.md` mục 4).
3. `Invoke-RestMethod http://127.0.0.1:8000/health` phải có `model_ready: true` và `fallback_model: false`.
4. Nếu DB trống, nạp dữ liệu demo bằng `seed_demo_data.py --url <URL> --clear`.
5. Mở `/ask`, hỏi "Summarize the last 24 hours", kiểm tra có link sự kiện và biểu đồ.
6. Nếu muốn thử Telegram, chạy `fallguard telegram test` và xác nhận tin tới điện thoại.
7. Nếu trình diễn giám sát trực tiếp bằng video ngã, nhớ rằng Telegram đang bật và sẽ nhắn thật tới chat đã cấu hình.
8. Nếu muốn thử gọi video, mở `/home` trên máy thứ hai trước, sau đó kiểm tra `/v1/calls/status` có `devices_online: 1`.

## 5. Dấu hiệu bất thường và cách xử lý

| Dấu hiệu | Nguyên nhân thường gặp | Xử lý |
|---|---|---|
| `/health` không trả lời | Server chưa chạy hoặc đã dừng | Bật lại server |
| `database` khác `ok` | Container DB dừng hoặc sai chuỗi kết nối | `docker compose up -d`, kiểm tra `FALLGUARD_DATABASE_URL` |
| `fallback_model: true` | Không tìm thấy checkpoint | Kiểm tra `artifacts/urfd_activity_v1/best.pt`, truyền `--checkpoint` |
| Có cú ngã nhưng không nhận Telegram | Telegram bị tắt (`FALLGUARD_TELEGRAM_ENABLED=false`), token hoặc chat id sai, hoặc mạng chặn | Kiểm tra biến, chạy `fallguard telegram test`, xem log |
| Cảnh báo cứ nhắc lại nhiều lần | Chưa ai bấm "Đã kiểm tra" | Bấm trên dashboard, bằng nút Telegram hoặc gọi `POST /v1/events/<id>/acknowledge` |
| Chatbot "chưa hiểu" câu hỏi | Chỉ hiểu các nhóm: sự kiện, rủi ro, xác nhận, chuyển động trước khi ngã, tóm tắt | Dùng câu gợi ý do chatbot trả về |
| Chatbot trả lời toàn số 0 | DB trống | Nạp dữ liệu demo hoặc chạy giám sát |

## 6. Nhật ký thay đổi

| Commit | Nội dung |
|---|---|
| `970f7fe` | Kiểm thử toàn bộ dự án, sửa lint, cô lập test khỏi DB thật, tài liệu 09 |
| `371d0aa` | FallGuard AI 2.1: điểm rủi ro, leo thang, giám sát trực tiếp, gọi video, PostgreSQL, Ask FallGuard |
| `672d474` | Phase 1: nhận diện hoạt động theo ngữ cảnh |

Các tài liệu liên quan: `09_verification_report_vi.md` (kết quả kiểm thử), `10_huong_dan_chay_vi.md` (cách chạy), `08_database_chat_vi.md` (DB và chatbot), `07_video_call_vi.md` (gọi video), `06_feature_upgrade_report_vi.md` (rủi ro và leo thang).
