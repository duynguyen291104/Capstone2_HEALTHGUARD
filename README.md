# Capstone2 HEALTHGUARD

## Chạy chung nhắc thuốc, OCR và AI té ngã — nhánh `confit-telegram`

```powershell
.\run-healthguard.cmd --with-ai --telegram-polling
```

Mở `http://localhost:3000`, đăng nhập **chủ nhóm** → **Kết nối thông báo**.
Liên kết Telegram một lần. Sau đó vào **Giám sát té ngã**, chọn một trong bốn mục;
giao diện AI tự mở cho nhóm chăm sóc, không cần chọn người hay nhấn **Mở**.
Cả lời nhắc thuốc và cảnh báo AI dùng **một bot**, gửi về Telegram đã liên kết của chủ nhóm đó.
AI chạy ở `http://localhost:8010`; backend ở `8000`; frontend ở `3000`.
Launcher tự cập nhật migration, chạy một receiver cho cả `/start` và nút phản hồi AI;
không cần tunnel và không cần chạy thêm `fallguard telegram discover` hoặc một AI polling khác.

Xem [hướng dẫn tích hợp Telegram, cấu hình và kiểm tra](docs/TELEGRAM_INTEGRATION.md).
Xem [phạm vi ghép hai nhánh và kiểm tra quyền](docs/CONFIT_TELEGRAM_CARE_MERGE.md).

Các mục bên dưới mô tả phần chăm sóc/nhắc thuốc gốc và cách chạy riêng khi phát triển.

Repository chung của nhóm HEALTHGUARD, gồm quản lý chăm sóc, nhắc uống thuốc, OCR đơn thuốc và FallGuard AI phát hiện té ngã. Nhánh `confit-telegram` tích hợp hai luồng thông báo trên cùng bot và tài khoản chủ nhóm.

## Phạm vi của module này

- Đăng ký, đăng nhập, đăng xuất và phiên đăng nhập có thể thu hồi.
- Hai vai trò theo từng nhóm gia đình: `OWNER` và `CAREGIVER`.
- Chủ nhà mời, phân công hoặc thu hồi người chăm sóc.
- Hồ sơ người được chăm sóc.
- Thuốc, lịch uống và các lần uống theo ngày.
- Xác nhận `Đã cho uống` hoặc `Chưa thể cho uống`.
- Worker nhắc tối đa theo cấu hình và chuyển sang `UNCONFIRMED` khi hết thời gian.
- Telegram là kênh thông báo tùy chọn; thao tác xác nhận được thực hiện trong web sau khi đăng nhập.
- Nhập đơn thuốc từ ảnh bằng OpenCV + Tesseract nội bộ, sửa bản nháp và xác nhận trước khi lưu.
- Cài đặt tài khoản: sửa thông tin cá nhân và đổi mật khẩu, thu hồi các phiên cũ.

`UNCONFIRMED` chỉ có nghĩa là chưa có xác nhận. Hệ thống không tự kết luận người cao tuổi đã bỏ thuốc, không chẩn đoán và không hướng dẫn thay đổi liều.

## Kiến trúc

```text
FE (Next.js) ──HTTP + HttpOnly cookie──> BE (FastAPI)
                                              │
                                              ├── PostgreSQL
                                              ├── Medication worker
                                              └── Telegram Bot API (tùy chọn)
```

| Thư mục | Nội dung |
|---|---|
| `FE` | Web Next.js bằng tiếng Việt |
| `BE` | API FastAPI, migration Alembic, worker và test |
| `AI` | FallGuard: phân tích camera/video, sự kiện, giao diện AI và adapter gửi cảnh báo qua backend |
| `docs` | Phạm vi, hợp đồng API và tiêu chí nghiệm thu |

## Yêu cầu trên máy

- PostgreSQL đang chạy ở cổng `5432`.
- Database `eldercare_dev` và login role `eldercare_app`.
- Python 3.12 trở lên.
- Node.js 20.9 trở lên và npm.
- Tesseract với ngôn ngữ Việt/Anh để đọc đơn thuốc; dùng `setup-ocr.cmd` theo [hướng dẫn OCR](docs/OCR_REVIEW_GUIDE.md). OpenCV được cài cùng dependencies Python.

Docker không bắt buộc cho môi trường phát triển hiện tại.

## Chạy nhanh trên máy đã cấu hình

Tại thư mục gốc, chỉ cần một cửa sổ PowerShell:

```powershell
.\run-healthguard.cmd
```

Mở `http://localhost:3000`. Lệnh này chạy API, worker và frontend; tự thử Telegram nếu đã có cấu hình. Lỗi tunnel/Telegram không làm tắt các chức năng web. Giữ cửa sổ mở, nhấn Ctrl+C để dừng các tiến trình do launcher tạo. Nếu cổng đã có ứng dụng chạy, launcher báo lỗi; không tự tắt tiến trình khác.

Khi demo không cần Telegram hoặc không có mạng:

```powershell
.\run-healthguard.cmd --local-only
```

Chế độ này không sửa `.env`; chỉ tắt Telegram trong lượt chạy đó. PostgreSQL vẫn phải hoạt động. Các hướng dẫn tách terminal bên dưới dành cho cài đặt mới hoặc phát triển từng thành phần.

Xem [checklist kiểm thử và bảo vệ](docs/DEFENSE_CHECKLIST.md), [hướng dẫn OCR](docs/OCR_REVIEW_GUIDE.md).

## 1. Chuẩn bị backend

Mở PowerShell tại repository:

```powershell
cd BE
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements-dev.txt
python .\scripts\configure_local.py
```

Lệnh cấu hình sẽ hỏi mật khẩu PostgreSQL hai lần ở chế độ ẩn, tự URL encode ký tự đặc
biệt, tự sinh `JWT_SECRET` và tạo `BE/.env`. Mật khẩu không xuất hiện trong câu lệnh hay
màn hình. Nếu `BE/.env` đã tồn tại, script chỉ ghi đè khi bạn gõ `GHI_DE`; có thể xem các
tùy chọn bằng `python .\scripts\configure_local.py --help`. Không commit file `.env` hoặc
gửi mật khẩu lên GitHub.

Tạo bảng bằng migration:

```powershell
alembic upgrade head
```

Chạy API:

```powershell
uvicorn app.main:app --reload --port 8000
```

Swagger được mở tại `http://localhost:8000/docs`.

## 2. Chạy worker nhắc thuốc

Mở PowerShell thứ hai:

```powershell
cd BE
.\.venv\Scripts\Activate.ps1
python -m app.worker
```

Worker tạo từng lần uống, lên lịch nhắc, dừng nhắc khi có phản hồi và báo OWNER khi hết thời gian xác nhận.

## 3. Chạy frontend

Mở PowerShell thứ ba:

```powershell
cd FE
npm install
Copy-Item .env.example .env.local
npm run dev
```

Mở `http://localhost:3000`.

## Luồng kiểm thử thủ công

1. Đăng ký tài khoản. Hệ thống tự đăng nhập nhưng chưa tạo nhóm.
2. Đặt tên và tạo nhóm chăm sóc ở màn hình tiếp theo; tài khoản trở thành `OWNER`.
3. Tạo hồ sơ người được chăm sóc.
4. Tạo lời mời và sao chép đường dẫn mời.
5. Mở đường dẫn ở cửa sổ ẩn danh. Người chăm sóc có thể tạo tài khoản mới hoặc đăng nhập tài khoản chưa thuộc nhóm để chấp nhận lời mời.
6. Chủ nhà phân công người chăm sóc cho hồ sơ và chọn từng quyền.
7. Chủ nhà tạo lịch thuốc.
8. Chạy worker một chu kỳ hoặc chờ tới giờ đã đặt.
9. Người chăm sóc mở trang `Hôm nay` và phản hồi lần uống.
10. Chủ nhà kiểm tra trạng thái và người đã phản hồi.

## Kiểm tra mã nguồn

Backend:

```powershell
cd BE
.\.venv\Scripts\Activate.ps1
pytest
```

Frontend:

```powershell
cd FE
npm test
npm run lint
npm run typecheck
npm run build
```

Xem hợp đồng và giới hạn module tại [`docs/MODULE_SCOPE.md`](docs/MODULE_SCOPE.md).
