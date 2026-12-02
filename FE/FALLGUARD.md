# Chạy FallGuard trong HealthGuard

## Cập nhật và chạy

1. Dừng HealthGuard và dashboard FallGuard cũ (nếu đang dùng cổng 8001). Launcher chạy Alembic khi bật AI. Để cập nhật thủ công từ thư mục gốc, dùng lệnh sau.

   ```powershell
   cd .\BE
   .\.venv\Scripts\python.exe -m alembic upgrade head
   cd ..
   ```

2. Nếu máy chưa có `AI\.venv`, cài theo [README AI](../AI/README.md). Không cần huấn luyện lại; dùng checkpoint và pose model đã có trong repo.
3. Từ thư mục gốc, chạy `./run-healthguard.cmd --with-ai`. Nếu chỉ muốn thử không gửi Telegram, dùng `./run-healthguard.cmd --with-ai --local-only`. Mở http://localhost:3000, đăng nhập, vào **Phát hiện té ngã**. Không cần mở thêm terminal AI.

## Camera và video

- **Phát hiện té ngã:** Bốn khung mặc định là Phòng khách, Phòng ngủ, Nhà bếp và Ban công. Có thể đổi tên từng khu vực. Chọn hồ sơ, nhập mã bật camera trên PowerShell một lần, rồi cấu hình và bật từng nguồn. Mỗi phiên có pipeline, hình xem trước, trạng thái, nút tắt và thời hạn kết nối riêng. Một nguồn không được mở trùng ở hai khung. Giữ trang mở; rời trang sẽ dừng các camera của trang đó.
- **DroidCam qua Wi-Fi:** Mở ứng dụng DroidCam trên cả bốn điện thoại, kết nối cùng mạng LAN với PC. Trong từng khung chọn nguồn điện thoại, nhập Wi-Fi IP và port đúng như ứng dụng hiển thị (thường là 4747). HealthGuard đọc trực tiếp `http://IP:port/video`, không cần ghép bốn điện thoại vào một camera ảo của Windows. Có thể thử URL này trong trình duyệt trên PC trước. Nếu điện thoại đang được DroidCam PC Client sử dụng, hãy dừng kết nối cũ trước khi thử nguồn trực tiếp. Chỉ hỗ trợ IP LAN IPv4; không nhập cả URL vào ô IP.
- **Webcam / DroidCam đã kết nối trên PC:** Vẫn có thể chọn nguồn camera trên máy và nhập số camera 0–9 như trước. Từng khung cần số camera khác nhau. Camera vật lý được mở trên máy chạy dịch vụ AI.
- **Phân tích video AI** nằm tại `/phan-tich-video`. Chọn clip tối đa 50 MB và 120 giây. Chế độ **Tự nhận diện** kiểm tra bố cục hình ảnh của clip. Với mẫu URFD có ảnh độ sâu bên trái và ảnh màu bên phải, AI phân tích nửa ảnh màu. Có thể chọn bố cục bằng tay. Cảnh báo từ mẫu URFD mang nhãn VIDEO MẪU. Trang kết quả hiển thị riêng sự kiện đã xác nhận, dấu hiệu cần xem lại, trường hợp thiếu dữ liệu tư thế và trường hợp chưa thấy dấu hiệu. Khi có dấu hiệu hoặc xác nhận, trang hiển thị thời điểm trong clip. Video kết quả có thời hạn một giờ. Tắt các camera đang chạy trước khi phân tích video.
- Tên khu vực và nguồn camera được lưu riêng theo tài khoản/hồ sơ trên trình duyệt. Mã bật camera và mã phiên không được lưu. Cả bốn khung ghi sự kiện cho hồ sơ đang chọn; đây không phải nhận dạng danh tính tự động giữa nhiều người.
- Bốn điện thoại cần bốn IP riêng, PC truy cập được từng IP và mạng không bật cô lập thiết bị. Độ mượt phụ thuộc Wi-Fi và khả năng xử lý của PC; nên bắt đầu với độ phân giải 640×480 hoặc 720p. Không cần huấn luyện lại model để dùng nhiều camera.
- Cả hai luồng dùng pipeline FallGuard của nhóm, không huấn luyện lại và không sửa lệnh CLI gốc. Lịch sử lưu ảnh JPEG, ngày giờ ghi nhận, mức xác nhận và trạng thái Telegram theo hồ sơ. Video có thêm vị trí trong clip. Khi video chỉ có dấu hiệu nghi ngờ, ảnh ở thời điểm đầu tiên có dấu hiệu được lưu để xem lại.

## Một bot cho hai loại thông báo

Vào **Kết nối thông báo → Tạo liên kết Telegram → Mở Telegram → Start**, rồi kiểm tra trạng thái trên web. Nếu đã liên kết **cùng bot HealthGuard hiện tại** thì dùng lại được. Bot nhận biết cuộc trò chuyện bằng `chat_id`, không phải số điện thoại hồ sơ.

- Tin nhắc thuốc và tin quá hạn chỉ gửi chủ nhóm đã liên kết bot, kể cả khi lịch giao riêng cho một người chăm sóc. Người chăm sóc vẫn xem lịch và phản hồi trên web theo quyền.
- Khi người chăm sóc xác nhận **Đã cho uống** trên web, worker gửi kết quả vào cùng cuộc trò chuyện Telegram của chủ nhóm. Tin có tên người được chăm sóc, thuốc, người xác nhận và thời điểm cho uống. Chủ nhóm tự xác nhận không tạo tin kết quả gửi lại cho chính mình.
- Cảnh báo té ngã cũng chỉ gửi chủ nhóm đã liên kết bot, khi ô gửi Telegram được chọn (mặc định bật). Video tải lên ghi rõ nguồn và mức độ nghi ngờ hoặc xác nhận. Cảnh báo là tin nhắn, không đính kèm ảnh/video. Bot chấp nhận gửi không có nghĩa người nhận đã đọc.
- Chỉ cấu hình Telegram của HealthGuard trong `BE/.env`. Không chép token sang FE hoặc khai báo Chat ID cố định cho luồng mới. Lệnh FallGuard cũ vẫn có cấu hình riêng nếu chạy độc lập; không chạy song song để tránh cảnh báo trùng.
- Sự kiện trùng ID không gửi lại. Hiện không có hàng đợi gửi lại tự động nếu bot từ chối hoặc mất kết nối; xem trạng thái ở lịch sử. Đây là công cụ hỗ trợ, không dùng làm kênh cấp cứu duy nhất.

## Triển khai và kiểm thử

Dịch vụ AI chỉ lắng nghe loopback cổng 8001 và yêu cầu khóa nội bộ do launcher sinh. FE đi qua API có đăng nhập và quyền theo hồ sơ. Mã bật camera là bí mật của phiên chạy, không đưa lên Git hoặc chia sẻ ngoài nhóm được phép. Chỉ dùng dữ liệu mẫu cho demo. Trước khi mở ra mạng, cần HTTPS và kiểm thử quyền, đồng thời rà soát vận hành camera và chính sách dữ liệu.
