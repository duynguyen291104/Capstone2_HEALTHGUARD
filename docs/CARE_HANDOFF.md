# Bàn giao phần quản lý chăm sóc và nhắc thuốc

## Chức năng hiện có

- Đăng ký, đăng nhập, đăng xuất; cài đặt tài khoản và đổi mật khẩu.
- Tạo nhóm, mời hoặc nhận lời mời, phân quyền OWNER/CAREGIVER theo nhóm.
- Quản lý hồ sơ người được chăm sóc, người chăm sóc và quyền xem/xác nhận theo từng hồ sơ.
- Tạo, sửa, ngừng và xóa khỏi danh sách các lịch đã ngừng; giữ lịch sử uống thuốc.
- Thuốc & lịch uống nhớ người đã chọn theo tài khoản và nhóm khi chuyển trang hoặc tải lại.
- OCR đọc ảnh đơn thuốc, đối chiếu và sửa bản nháp trước khi tạo lịch.
- Trang Hôm nay hiển thị từng lần uống, cho phản hồi theo quyền và ghi người thực hiện.
- Worker nhắc thuốc, đánh dấu Chưa xác nhận và gửi Telegram cho chủ nhóm.
- Liên kết Telegram riêng của phần chăm sóc, có xác nhận khi chuyển giữa tài khoản.

## Cách khởi chạy

```powershell
.\run-healthguard.cmd
```

Chỉ cần môi trường backend, frontend, PostgreSQL và Tesseract cho OCR. Không cần môi trường AI, checkpoint, camera hay cổng 8010. Telegram dùng cấu hình `BE/.env` và receiver của phần nhắc thuốc.

## Khi các thành viên ghép module khác

- Mã chăm sóc ở `FE/`, `BE/`; hợp đồng quyền và dữ liệu ở `MODULE_SCOPE.md`.
- Định danh hồ sơ dùng `elder_profiles.id`; xác thực cookie và phân quyền hiện tại cần được giữ nguyên.
- Bot của module khác dùng token và receiver riêng, không sửa hay dùng receiver nhắc thuốc này để xử lý sự kiện của module khác.
- Menu, các trang giám sát, gateway, API chuyển tiếp và worker cảnh báo AI cũ đã được gỡ khỏi mã chạy.
- Giữ lịch sử Alembic đã có để database trên máy đang dùng vẫn cập nhật được; không xóa hoặc đổi revision đã áp dụng. Các bảng cảnh báo của bản ghép cũ không được module chăm sóc sử dụng hay xử lý. Nhóm tự chốt migration cho module mới khi ghép.
- Không reset database, không đổi cấu trúc các bảng chăm sóc ngoài phạm vi tích hợp đã thống nhất.

## Kiểm tra trước khi đẩy nhánh

```powershell
cd BE
.\.venv\Scripts\python.exe -m pytest
cd ..\FE
npm test
npm run lint
npm run typecheck
npm run build
```

Các kiểm thử tự động dùng dữ liệu cô lập và không gửi Telegram thật. Sau khi ghép module mới, nhóm cần kiểm thử tích hợp lại.
