# Ghép phần chăm sóc và giữ nguyên FallGuard

Áp dụng cho `confit-telegram`. Nguồn chăm sóc là `tich-hop-ai-healthguard`
ở commit `7681b9f`; nền AI và Telegram là `confit-telegram` ở `12285e3`.

## Phạm vi

- Mang sang luồng mã phòng/mật khẩu tham gia nhóm, hồ sơ và phân quyền người chăm sóc,
  lịch thuốc theo ngày, chỉnh lịch, nhập đơn OCR có bước kiểm tra và thông báo kết quả xác nhận.
- Không mang hai màn hình cũ `/te-nga`, `/phan-tich-video` cùng API proxy cũ sang nhánh này.
- Chủ nhóm có menu Giám sát té ngã gồm Tổng quan, Hỏi FallGuard, Phân tích, Thiết bị tại nhà.
  Các mục mở ứng dụng FallGuard hiện có trong khung trang, theo hồ sơ chủ nhóm chọn.
- Toàn bộ tệp được Git theo dõi trong `AI/` giữ nguyên so với `12285e3`.
  Model, thuật toán và bốn trang FallGuard không được viết lại.
- Lớp kết nối mới nằm ở `healthguard_ai_gateway.py`, bên ngoài `AI/`.
  Launcher chạy lớp này thay cho lệnh phục vụ AI độc lập.
- Giữ một Telegram receiver cho liên kết tài khoản và nút phản hồi AI.
  Cảnh báo và nhắc thuốc được định tuyến tới Telegram của chủ nhóm tương ứng.

## Quyền truy cập

Menu và nội dung giới thiệu AI được ẩn với CAREGIVER đã đăng nhập.
Trang web có kiểm tra vai trò; cổng AI còn xác minh phiên HealthGuard và quyền sở hữu
hồ sơ ở backend cho từng yêu cầu HTTP hoặc lúc mở WebSocket.
Sao chép liên kết của OWNER sang phiên CAREGIVER không cấp quyền.
Token hồ sơ nằm trong cookie HttpOnly; header do trình duyệt tự gửi không thay thế token này.
Chỉ kiểm tra sức khỏe và callback Telegram có xác thực dịch vụ được đi qua mà không cần phiên OWNER.

Nếu camera đang theo dõi một hồ sơ khác, phải dừng phiên camera trước khi đổi hồ sơ.
WebSocket đã mở được xác thực lúc kết nối; khi đổi tài khoản, đóng trang AI cũ và mở lại từ web.
Máy chủ AI hiện giữ một phiên camera trực tiếp như thiết kế hiện có của FallGuard.

## Database

Migration hợp nhất `20261209_unify_care_telegram` nối lịch sử chăm sóc và Telegram.
Launcher gọi `alembic upgrade head` trước khi khởi động các thành phần.
Không cần xoá database hoặc chạy lại initial schema.
Đã kiểm tra nâng cấp từ initial schema, head chăm sóc và head Telegram bằng SQLite riêng;
đã sinh SQL PostgreSQL offline. Chưa xác nhận migration trên PostgreSQL thực trong phiên này.

## Chạy

Đóng các launcher/poller cũ. PostgreSQL cần hoạt động và `BE/.env` cần đúng thông tin
database cùng cặp `TELEGRAM_BOT_TOKEN` / `TELEGRAM_BOT_USERNAME` của cùng một bot.
Không chia sẻ giá trị token.

```powershell
cd G:\cap2\Capstone2_HEALTHGUARD
git branch --show-current
.\run-healthguard.cmd --with-ai --telegram-polling
```

1. Mở `http://localhost:3000`, đăng nhập chủ nhóm.
2. Vào Kết nối thông báo để liên kết Telegram và kiểm tra trạng thái.
3. Vào Giám sát té ngã, chọn mục và hồ sơ, nhấn Mở.
4. Dùng bốn chức năng FallGuard hiện có. Dừng camera trước khi đổi hồ sơ.
5. Tạo lịch thuốc sắp tới và thử một video té ngã mẫu; kiểm tra cả hai thông báo tới
   đúng cuộc trò chuyện Telegram của chủ nhóm.
6. Đăng nhập CAREGIVER trong cửa sổ riêng: kiểm tra chỉ thấy phần chăm sóc được phân quyền,
   không có menu AI; mở `http://localhost:8010/ask` phải bị từ chối.

Trên trình duyệt dùng `localhost` nhất quán cho ba cổng 3000/8000/8010.
Liên kết cuộc gọi trên thiết bị khác cần phiên OWNER và hồ sơ đã mở tại thiết bị đó.
Không chạy thêm `fallguard serve`, `telegram discover` hoặc poller dùng cùng bot khi launcher đang chạy.

## Kiểm tra tự động

- Backend: 150 passed, 1 skipped; gồm quyền thực ở backend/AI gateway, lịch thuốc,
  OCR, mã phòng, callback và định tuyến Telegram hai chủ nhóm, nâng cấp migration.
- Frontend: 25 tests passed; lint, TypeScript và production build thành công.
- Khởi tạo cổng AI với ứng dụng và checkpoint thật: model sẵn sàng, không dùng fallback;
  bốn trang `/`, `/ask`, `/analytics`, `/home` trả HTML thành công qua cổng mới.
  Phép thử dùng runtime SQLite tạm riêng và giả lập backend xác thực, không gửi Telegram.
- Kiểm tra nguồn: `git diff -- AI` phải rỗng; các ref `main` và `tich-hop-ai-healthguard`
  không thay đổi. Các sửa đổi nằm trong working tree của `confit-telegram`, chưa commit/push.
- Telegram dùng provider giả trong kiểm thử; chưa xác nhận giao nhận Telegram thực
  hoặc toàn bộ stack kết nối PostgreSQL thực do giới hạn kết nối của môi trường chạy lệnh.

Kết quả kiểm thử AI từ lần sửa Telegram trước nằm trong `TELEGRAM_INTEGRATION.md`.
Không coi các phép thử offline là bằng chứng đã chạy toàn bộ demo trực tiếp.
