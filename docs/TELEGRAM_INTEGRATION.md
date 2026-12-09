# Telegram nhắc thuốc của HealthGuard

## Phạm vi

Bot của phần quản lý chăm sóc chỉ xử lý liên kết tài khoản, chuyển liên kết có xác nhận, tin kiểm tra kết nối và thông báo lịch uống thuốc. Không chuyển callback hay thông báo tới dịch vụ AI. Các thành viên ghép thêm module sẽ cấu hình bot riêng cho phần của họ.

Mỗi tài khoản HealthGuard lưu Telegram nhận tin riêng. Một Telegram chỉ gắn với một tài khoản HealthGuard tại một thời điểm. Đăng xuất web không tự chuyển Telegram sang tài khoản khác.

## Cấu hình và chạy

Cài dependencies backend, frontend và PostgreSQL theo README. Cấu hình trong `BE/.env`:

```dotenv
TELEGRAM_BOT_TOKEN=<token bot nhắc thuốc>
TELEGRAM_BOT_USERNAME=<username cùng bot, không có @>
```

Không đưa token thật vào Git, ảnh chụp hay log.

```powershell
.\run-healthguard.cmd
```

Nếu có token và username, launcher tự chạy một receiver polling. Receiver xác minh username khớp token và bỏ webhook cũ mà không xóa cập nhật đang chờ. Không chạy thêm một polling khác cho cùng bot.

Có thể chỉ định rõ polling bằng `--telegram-polling`. Chế độ webhook cũ vẫn được hỗ trợ nếu chỉ cấu hình token và `TELEGRAM_WEBHOOK_SECRET`; máy chủ webhook cần HTTPS công khai và không được dùng đồng thời với polling.

Không gửi Telegram khi demo offline:

```powershell
.\run-healthguard.cmd --local-only
```

Chế độ này không sửa file cấu hình; PostgreSQL vẫn phải hoạt động.

## Liên kết Telegram

1. Đăng nhập chủ nhóm và mở **Kết nối thông báo**.
2. Chọn **Tạo liên kết Telegram**, mở bot và nhấn **Start**. Nếu cần, sao chép nguyên lệnh `/start` kèm mã đang hiển thị trên web.
3. Chỉ gửi `/start` không tạo liên kết. Mã từ web chỉ dùng một lần, hết hạn sau 15 phút.
4. Nếu Telegram đã gắn với tài khoản khác, bot yêu cầu **Chuyển liên kết** hoặc **Hủy**. Chỉ chuyển sau khi xác nhận trong đúng cuộc trò chuyện riêng, trước khi mã hết hạn.
5. Quay lại web, chọn **Kiểm tra lại trạng thái**, rồi **Gửi tin kiểm tra**. Tin kiểm tra ghi tên tài khoản đang đăng nhập và gửi tới Telegram đã liên kết của tài khoản đó.

Không gửi liên kết cá nhân cho người khác. Không cho phép liên kết vào nhóm, supergroup hay kênh. Người chăm sóc tiếp tục xem và xác nhận công việc trên web theo phân quyền, không cần liên kết Telegram.

## Lời nhắc thuốc

- Worker tạo từng lần uống và nhắc theo lịch đã lưu, ví dụ đúng giờ, sau 15, 30 và 45 phút.
- Khi có phản hồi trên web, worker dừng nhắc cho lần uống đó. Sau thời hạn chưa có phản hồi, trạng thái là **Chưa xác nhận**.
- Thông báo gửi tới Telegram của chủ nhóm; không dùng số điện thoại trong hồ sơ hoặc Telegram của người chăm sóc.
- Tin có đường dẫn mở đúng ngày và lần uống trên trang **Hôm nay**; cần đăng nhập và có quyền để xem hoặc xác nhận.
- Worker lưu trạng thái gửi và thử lại khi có lỗi tạm thời. Trước khi gửi, hệ thống kiểm tra người nhận hiện tại. Việc đổi liên kết không đổi quyền sở hữu hồ sơ, lịch thuốc hoặc nhóm.
- Telegram không bảo đảm gửi đúng một lần tuyệt đối nếu mất mạng sau khi bên nhận đã nhận nhưng trước khi phản hồi.

## Kiểm tra

| Tình huống | Kết quả cần thấy |
|---|---|
| Chủ nhóm liên kết Telegram | Web lưu liên kết sau khi bot xác nhận |
| Telegram đang gắn tài khoản khác | Chỉ chuyển sau khi xác nhận trong bot |
| Gửi tin kiểm tra | Đúng Telegram, có tên tài khoản web hiện tại |
| Đến giờ uống thuốc | Lời nhắc tới Telegram của chủ nhóm |
| Người chăm sóc xác nhận trên web | Lần uống cập nhật, dừng các lời nhắc tiếp theo |
| Hết thời hạn chưa phản hồi | Hiển thị Chưa xác nhận và gửi thông báo theo lịch |
| Nút của bot/module khác | Bỏ qua, không chuyển tiếp sang dịch vụ khác |
| Chưa cấu hình Telegram | Các chức năng web vẫn hoạt động |

Tin kiểm tra chỉ xác minh đường gửi; lời nhắc thực tế còn cần worker và lịch có lần uống tới hạn. Không dùng kết quả kiểm thử giả lập để khẳng định đã giao nhận Telegram thật.
