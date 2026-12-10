# HealthGuard Web

Giao diện Next.js cho module hồ sơ người cao tuổi, phân quyền người chăm sóc và lịch uống thuốc.

## Yêu cầu

- Node.js 20.9 trở lên (máy hiện tại đang dùng Node.js 24).
- Backend FastAPI chạy tại `http://localhost:8000`.

## Chạy trên máy cá nhân

```bash
npm install
copy .env.example .env.local
npm run dev
```

Mở `http://localhost:3000`.

Biến môi trường:

```text
NEXT_PUBLIC_API_URL=http://localhost:8000/api/v1
```

Frontend gửi cookie phiên với `credentials: "include"` và tự gắn `X-Care-Group-ID` cho các API thuộc nhóm chăm sóc hiện tại.

## Các màn hình

- `/`: trang giới thiệu.
- `/dang-ky`: đăng ký tài khoản; chưa yêu cầu nhập tên nhóm.
- `/dang-nhap`: đăng nhập.
- `/tao-nhom`: tạo nhóm gia đình hoặc tham gia bằng mã phòng khi chưa có nhóm.
- `/nhom-cham-soc`: chuyển nhóm, tạo nhóm gia đình, tham gia bằng mã phòng hoặc rời nhóm mình đang chăm sóc.
- `/tham-gia?token=...`: dùng tài khoản hiện tại hoặc tạo tài khoản mới để nhận lời mời khớp email.
- `/hom-nay`: các lần uống thuốc cần xử lý.
- `/giam-sat`: tổng quan giám sát té ngã FallGuard AI.
- `/giam-sat/hoi-dap`: hỏi FallGuard về sự kiện.
- `/giam-sat/phan-tich`: biểu đồ và thống kê té ngã.
- `/giam-sat/thiet-bi-tai-nha`: màn hình thiết bị nhận cuộc gọi.
- `/nguoi-duoc-cham-soc`: quản lý hồ sơ người cao tuổi.
- `/nguoi-cham-soc`: mời, phân công và cấp quyền cho người chăm sóc.
- `/lich-thuoc`: thiết lập, sửa và ngừng lịch thuốc.
- `/thong-bao`: liên kết Telegram để nhận nhắc thuốc.

Bốn trang FallGuard là giao diện React native của HealthGuard, không dùng iframe.
Frontend gọi API AI qua đường dẫn cùng nguồn `/api/fallguard/*`; Next.js chuyển tiếp
request đến `FALLGUARD_INTERNAL_URL` (mặc định `http://127.0.0.1:8002`). Biến
`NEXT_PUBLIC_FALLGUARD_URL` chỉ còn được dùng cho kết nối WebSocket thời gian thực.
Hai dịch vụ phải cùng chạy để các trang giám sát có dữ liệu AI.

Deep link từ Telegram dùng `/hom-nay?date=YYYY-MM-DD&occurrence=<uuid>&group=<uuid>` để mở đúng nhóm, đúng ngày và tự cuộn đến lần uống tương ứng.

## Kiểm tra trước khi ghép nhánh

```bash
npm run lint
npm run typecheck
npm run build
```
