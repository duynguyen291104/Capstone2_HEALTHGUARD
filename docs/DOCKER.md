# Chạy HealthGuard bằng Docker

## Cài lần đầu trên Windows

1. Cài Git để clone repo, rồi mở Docker Desktop và đợi Linux Engine sẵn sàng. Nếu đã có bản HealthGuard chạy trực tiếp dùng cổng 3000 hoặc 8000, dừng bản đó trước.
2. Clone nhánh `tich-hop-ai-healthguard` sau khi nhóm đã cập nhật các file Docker lên Git. Mỗi thành viên mở PowerShell tại thư mục chứa `compose.yaml` và chạy:

   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\run-healthguard-docker.ps1
   ```

   Launcher tạo file `.env` ở thư mục gốc với mật khẩu PostgreSQL, khóa JWT, khóa FallGuard và mã camera riêng cho máy. Giữ file này cùng bản clone để lần sau còn dùng được dữ liệu trong volume. Lần đầu cần Internet để tải image và thư viện, đặc biệt là PyTorch CPU.
3. Mở [HealthGuard](http://localhost:3000). Đăng ký tài khoản và tạo nhóm chăm sóc. [Swagger](http://localhost:8000/docs) có sẵn để xem API.

Docker tự cài Node.js, Python, PostgreSQL và Tesseract trong các image. Docker cũng tạo database, chạy Alembic và khởi động worker. Dữ liệu cài đặt mới nằm trong volume `postgres-data` của Compose. Nếu trước đó bạn đã chạy bằng PostgreSQL cài trực tiếp trên Windows, Docker sẽ bắt đầu với database riêng.

## Chạy thủ công trên Linux hoặc macOS

Cần Docker Engine có Compose v2 hoặc Docker Desktop ở chế độ Linux containers, cùng `openssl` trên máy. Lần đầu, từ thư mục gốc, tạo `.env` bằng lệnh sau. Nếu file đã tồn tại, giữ nguyên để dùng lại database.

```sh
if [ ! -e .env ]; then
  for key in HEALTHGUARD_POSTGRES_PASSWORD HEALTHGUARD_DB_PASSWORD HEALTHGUARD_JWT_SECRET HEALTHGUARD_AI_KEY HEALTHGUARD_CAMERA_CODE; do
    printf '%s=%s\n' "$key" "$(openssl rand -hex 24)"
  done > .env
fi
docker compose up --build -d --wait
```

Image AI dùng Linux x86-64 để khớp với bản MediaPipe của dự án. Trên máy ARM, Docker cần chạy image AI qua mô phỏng x86-64.

## Kiểm tra sau khi chạy

- Chạy `docker compose ps -a`. `db`, `api`, `ai` và `web` phải khỏe, `worker` chạy và `migrate` thoát với mã 0.
- Thử đăng ký, tạo nhóm, thêm hồ sơ người cao tuổi và tạo lịch thuốc. Để thử OCR, dùng ảnh `docs/demo-prescription.png` trong màn hình **Lịch thuốc**.
- Để thử AI bằng video, vào **Phát hiện té ngã**, chọn hồ sơ, tải `AI/demo_videos/01_FALL_CONFIRMED_URFD_fall-19.mp4`, bật **Video mẫu URFD** và phân tích.
- Docker Desktop không tự gắn webcam Windows vào container Linux. Để demo webcam tích hợp trên Windows, dùng [cách chạy HealthGuard trực tiếp với FallGuard](../FE/FALLGUARD.md). Bản Docker hỗ trợ demo video trên Windows ngay sau khi build.
- Telegram mặc định để trống. Khi muốn nhận thông báo thật, cấu hình ba biến Telegram trong `.env` gốc và đăng ký webhook HTTPS tới `/api/v1/integrations/telegram/webhook` theo [hướng dẫn backend](../BE/README.md#telegram). Sau đó chạy lại Compose và liên kết bot trên web.

## Lệnh sử dụng hằng ngày

| Việc cần làm | Lệnh ở thư mục gốc |
| --- | --- |
| Chạy lại với image đã build | `docker compose up -d --wait` |
| Cập nhật sau khi pull code mới | `docker compose up --build -d --wait` |
| Xem trạng thái và log | `docker compose ps -a` và `docker compose logs --tail 100` |
| Dừng và giữ dữ liệu | `docker compose down` |

Nếu cổng 3000 hoặc 8000 đang bận, sửa `HEALTHGUARD_WEB_PORT` hoặc `HEALTHGUARD_API_PORT` trong `.env` gốc rồi chạy lại với `--build`. Mở web bằng `http://localhost:<cổng-web>` để khớp cấu hình đăng nhập. Web và API chỉ được mở từ máy đang chạy Docker. PostgreSQL và FallGuard giao tiếp trong mạng nội bộ của Compose.
