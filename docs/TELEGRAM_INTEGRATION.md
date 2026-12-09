# HEALTHGUARD: chạy chung AI và nhắc thuốc với một Telegram bot

Áp dụng cho nhánh `confit-telegram`. Không cần sửa hay merge vào `main` để chạy nhánh này.

## 1. Vấn đề và cách sửa

Bản gốc dùng webhook của backend để nhận `/start` liên kết tài khoản, trong khi FallGuard có thể dùng
`getUpdates` riêng cho nút phản hồi. Telegram không cho webhook và polling cùng nhận cập nhật của một bot.
AI cũng dùng danh sách chat ID cố định, khác với `User.telegram_chat_id` của HealthGuard.

Luồng tích hợp mới:

1. Backend sở hữu bot token và liên kết tài khoản Telegram của người dùng như trước.
2. Chỉ một receiver `app.telegram_polling` nhận cả `message` và `callback_query`.
3. `/start` đi qua cùng bộ xử lý liên kết như webhook. Nút AI chuyển đến FallGuard qua API nội bộ có khoá riêng.
4. Chủ nhóm vào Giám sát té ngã trong HealthGuard; AI tự mở qua liên kết có chữ ký của nhóm, không cần chọn hồ sơ. Mỗi phiên camera/video giữ riêng ngữ cảnh nhóm này.
5. AI gửi cảnh báo, ảnh, nhắc lại và kết quả xử lý đến backend. Backend tìm **đúng chủ nhóm còn hoạt động**,
   rồi dùng Telegram đã liên kết của chủ nhóm. Không lấy chat ID do trình duyệt gửi và không dùng chat ID chung của AI.
6. Lời nhắc thuốc cũng gửi cho OWNER của nhóm. CAREGIVER tiếp tục xem và xác nhận công việc trong web.

AI và nhắc thuốc được phép gửi đồng thời qua một bot; phần cần dùng chung một nơi duy nhất là **nhận cập nhật**.
Tham khảo: <https://core.telegram.org/bots/api#getupdates> và <https://core.telegram.org/bots/api#setwebhook>.

### Một bot, nhiều tài khoản HealthGuard

Bot dùng chung cho cả hệ thống. Mỗi tài khoản HealthGuard lưu Telegram nhận tin riêng.
Một Telegram chỉ gắn với một tài khoản HealthGuard tại một thời điểm.
Đăng xuất tài khoản web A rồi đăng nhập B không tự chuyển liên kết từ A sang B.

- Test hai chủ nhóm đồng thời: dùng hai tài khoản Telegram, mỗi tài khoản mở liên kết
  được tạo từ đúng tài khoản HealthGuard của mình. Cả hai vẫn dùng cùng bot.
- Test lần lượt bằng một Telegram: đăng nhập tài khoản web mới, tạo liên kết mới,
  gửi nguyên lệnh `/start` có mã vào bot. Nếu Telegram đang gắn với tài khoản cũ,
  bot báo rõ tài khoản mới **CHƯA** liên kết và đưa nút **Chuyển liên kết** / **Hủy**.
- Chỉ khi bấm **Chuyển liên kết** trong đúng cuộc trò chuyện riêng, trước khi mã hết hạn,
  hệ thống mới gỡ liên kết cũ và gắn Telegram với tài khoản mới. Dữ liệu nhóm, hồ sơ,
  thuốc và quyền sở hữu vẫn thuộc tài khoản ban đầu.
- Sau chuyển, tài khoản cũ không nhận thông báo qua Telegram này. Muốn quay về A,
  đăng nhập A, tạo liên kết mới rồi xác nhận chuyển lại theo cùng cách.
- Không cần sửa bot token, chat ID trong database hoặc tạo bot mới khi đổi tài khoản web.

Tại **Kết nối thông báo**, nhãn đã lưu liên kết không đồng nghĩa đã kiểm tra giao nhận.
Chọn **Kiểm tra lại trạng thái**, rồi **Gửi tin kiểm tra**. Tin chứa tên tài khoản web
đang đăng nhập; API chỉ gửi tới Telegram đã liên kết của chính chủ nhóm đó.
Thao tác này kiểm tra đường gửi trực tiếp; nhắc thuốc/cảnh báo vẫn cần worker và nguồn sự kiện hoạt động.

## 2. Chuẩn bị

- Checkout `confit-telegram` và giữ nguyên nhánh `main`.
- PostgreSQL cho backend đang chạy; thông tin kết nối nằm trong `BE/.env`.
- Backend đã cài `BE/requirements-dev.txt`, frontend đã `npm install`.
- AI đã cài dependencies đúng `AI/pyproject.toml`/`uv.lock`. Nếu báo thiếu `sqlalchemy`, chạy từ gốc:

```powershell
cd AI
.\.tools\uv\uv.exe sync --extra dev
cd ..
```

Nếu lần đầu cài AI, dùng `AI/scripts/bootstrap.ps1` theo `AI/README.md`.
Các checkpoint và pose model có sẵn của dự án vẫn được dùng; bản sửa Telegram không huấn luyện lại AI.

Trong `BE/.env` cần đúng cặp:

```dotenv
TELEGRAM_BOT_TOKEN=<token bot của nhóm>
TELEGRAM_BOT_USERNAME=<username cùng bot, không có @>
```

Không đưa token thật vào commit, ảnh chụp hay tài liệu nộp. Không cần cấu hình `FALLGUARD_TELEGRAM_CHAT_ID`.
Launcher ưu tiên cấu hình Telegram của BE, không lấy các ô Telegram rỗng trong `.env` gốc để ghi đè.
Receiver kiểm tra username khớp token trước khi chuyển bot sang polling.
Nếu đổi sang bot khác, người dùng cần mở bot mới và liên kết lại trên web.

Khoá giao tiếp AI/backend tách biệt với JWT đăng nhập. Launcher tự tạo và giữ ở
`AI/runtime/.healthguard-service.key` (git-ignored), hoặc dùng `FALLGUARD_SERVICE_KEY` trong `BE/.env` nếu đã cấu hình.
Không chia sẻ khoá hoặc liên kết mở AI. Không xoá file khoá khi còn cảnh báo chờ gửi.

## 3. Chạy toàn bộ dự án

Dừng các cửa sổ chạy HealthGuard/FallGuard cũ, đặc biệt các phiên polling/discover của cùng bot.
Mở một PowerShell tại thư mục dự án:

```powershell
cd G:\cap2\Capstone2_HEALTHGUARD
git branch --show-current
.\run-healthguard.cmd --with-ai --telegram-polling
```

Nhánh phải là `confit-telegram`. Launcher thực hiện:

- `alembic upgrade head`: bổ sung mã phòng, cấu trúc chăm sóc và hàng đợi `fallguard_deliveries` còn thiếu; hợp nhất hai lịch sử migration, không xoá dữ liệu chăm sóc cũ.
- API `8000`, worker, AI `8010`, frontend `3000`, một Telegram receiver.
- Worker kiểm tra hàng đợi khoảng 5 giây/lượt trong chế độ tích hợp.
- Tắt polling/token/chat ID Telegram độc lập của AI trong môi trường tiến trình con.
- Kiểm tra tiến trình sẵn sàng và dọn đúng các tiến trình con khi dừng bằng Ctrl+C.

Mở **http://localhost:3000** và vào Giám sát té ngã để bắt đầu giám sát.

1. Đăng nhập tài khoản OWNER; tạo nhóm và hồ sơ nếu chưa có.
2. Vào **Kết nối thông báo** → **Tạo liên kết Telegram** → mở Telegram và nhấn **Start**.
3. Nếu bot yêu cầu chuyển liên kết, xác nhận trong bot trước. Quay lại web → **Kiểm tra lại trạng thái**; phải thấy đã lưu liên kết. Chọn **Gửi tin kiểm tra** và kiểm tra tin trong Telegram.
4. Vào **Giám sát té ngã** → **Tổng quan**, **Hỏi FallGuard**, **Phân tích** hoặc **Thiết bị tại nhà**; giao diện tự mở ngay.
5. Dashboard AI hiển thị tên nhóm chăm sóc. Chọn camera/video và thao tác như giao diện AI hiện tại; cảnh báo mới gắn với nhóm, không tự gán tên người đầu tiên.
6. Tạo lịch thuốc cho một hồ sơ để thử lời nhắc. Trang thuốc nhớ người đã chọn khi chuyển trang và quay lại. Chủ nhóm nhận cả nhắc thuốc và cảnh báo ngã trong cùng cuộc trò chuyện với bot.

Dashboard AI giữ giao diện và luồng phân tích cũ. Phân tích video ghi sẵn vẫn là cảnh báo từ video;
không diễn giải đó là một sự cố trực tiếp mới tại nhà.
Nút gọi video chỉ xuất hiện khi cấu hình cuộc gọi và địa chỉ HTTPS công khai hợp lệ của AI như hướng dẫn AI trước đây.
Các trang và API AI yêu cầu phiên đăng nhập OWNER của HealthGuard cùng quyền giám sát nhóm.
CAREGIVER không thấy menu AI và bị từ chối khi mở URL trực tiếp. Dùng cùng hostname
`localhost` cho web, backend và AI trên trình duyệt để cookie đăng nhập được gửi đúng.
Liên kết cuộc gọi mở trên điện thoại/trình duyệt khác cũng cần đăng nhập OWNER và mở Giám sát té ngã tại đó trước.

Không cần mở thêm terminal chạy worker hoặc AI khi đã dùng launcher. Cổng bị chiếm sẽ được báo;
launcher không tự tắt chương trình lạ để giải phóng cổng.

Chạy thử không gửi Telegram:

```powershell
.\run-healthguard.cmd --with-ai --local-only
```

Chế độ này tắt Telegram cho lượt chạy, không sửa `.env`. Nó không phải phép thử giao nhận Telegram thật.

## 4. Hàng đợi, gửi lại và an toàn người nhận

- AI lưu thông báo vào `AI/runtime/healthguard-outbox.sqlite3` trước khi chuyển sang backend.
  Nếu backend tạm mất kết nối, tác vụ nền thử lại khoảng 1 giây/lượt và giữ đúng ngữ cảnh của từng sự kiện.
  Việc gửi qua mạng không chặn vòng suy luận hoặc phản hồi phân tích video.
- Backend lưu hàng đợi PostgreSQL; cùng `event_id + stage + owner` chỉ có một bản ghi.
  Hai bên cùng nhận lại một yêu cầu không tạo hai thông báo độc lập.
- Mỗi thông báo thử gửi tối đa 3 lần, chờ khoảng 15 rồi 30 giây giữa các lần lỗi.
- Backend kiểm tra lại chủ nhóm và Telegram liên kết trước từng lần gửi; các cảnh báo theo hồ sơ cũ vẫn kiểm tra trạng thái hồ sơ đó.
  Không tìm được người nhận hợp lệ thì ghi lỗi; không gửi sang người dùng khác hoặc chat mặc định.
- Sự kiện standalone cũ chưa được gắn ngữ cảnh HealthGuard không tự chọn người nhận. Phiên có thông báo
  phải được mở qua Giám sát té ngã từ HealthGuard.
- Telegram không cung cấp idempotency key cho `sendMessage`/`sendPhoto`. Nếu mạng mất đúng lúc Telegram
  đã nhận tin nhưng chưa trả lời, lần thử lại vẫn có thể tạo bản trùng. Không thể cam kết giao nhận đúng một lần tuyệt đối.
- Chỉ chat riêng đang liên kết của đúng chủ nhóm được dùng nút xác nhận AI. Lệnh từ nhóm/chat khác bị từ chối.
- Khoá dịch vụ, bot token và mã liên kết không xuất hiện trong log giao nhận; routing grant được loại khỏi API/event push công khai.

## 5. Kiểm tra sau khi chạy

| Kiểm tra | Kết quả cần thấy |
|---|---|
| Mở web, API, dashboard AI | Cả ba cùng hoạt động; không tranh cổng `8000` |
| Liên kết OWNER | Web hiện đã liên kết; bot xác nhận thành công |
| Đến giờ một liều | Nhắc thuốc tới Telegram của OWNER |
| Camera/video tạo confirmed fall | Cảnh báo AI tới cùng bot/cùng chat của OWNER; có ảnh nếu trích xuất được |
| Nhấn Đã kiểm tra/Cảnh báo giả | AI ghi nhận phản hồi và dừng nhắc lại sự kiện đó |
| Hai OWNER thuộc hai nhóm | Mỗi cảnh báo chỉ tới chủ nhóm được gắn |
| Vào AI khi nhóm chưa có hồ sơ | Giao diện tự mở, không hiện khung chọn người |
| Grant thiếu hoặc sai | AI từ chối bắt đầu phân tích/giám sát có cảnh báo |
| Tạm mất kết nối backend | Thông báo AI còn trong outbox và chuyển lại khi backend phục hồi |

Các phép thử tự động dùng dữ liệu giả, SQLite riêng và provider giả; không gửi cảnh báo tới người thật.
Kết quả kiểm thử tự động không thay thế bước kiểm tra Telegram thật trên bot và máy chạy demo.

## 6. Xử lý lỗi

- **409 Conflict**: còn webhook/poller khác dùng cùng bot. Dừng tất cả phiên cũ trên máy khác nếu có,
  rồi chỉ chạy một launcher. Receiver không tự xoá pending updates và không chạy vòng lặp giành bot.
- **Sai username/token**: sửa đúng cặp trong `BE/.env`, không sửa chat ID bằng tay.
- **AI chưa chọn hồ sơ**: mở lại AI từ **Giám sát té ngã**, chọn hồ sơ rồi nhấn **Mở**.
- **401/403 trên AI**: đăng nhập OWNER ở `http://localhost:3000`; dùng `localhost`, tránh trộn với `127.0.0.1`. CAREGIVER bị chặn theo thiết kế.
- **Không cập nhật được database**: kiểm tra PostgreSQL đang chạy và `DATABASE_URL`. Migration không tự tạo service PostgreSQL.
- **Thiếu dependency AI**: sync môi trường AI như mục 2; cần mạng cho những gói chưa có trong cache.
- **Đã liên kết nhưng bot không gửi**: kiểm tra bot có bị chặn không, OWNER/hồ sơ còn hoạt động không,
  và log `Fall notification ... attempt ... failed`. Lịch sử hàng đợi backend có `attempts`, `delivered`, `error`.
- **Không gửi ảnh**: kiểm tra snapshot AI; khi không có ảnh, thông báo vẫn có thể gửi dạng văn bản.

Không sửa token, chat ID hay JWT secret vào mã nguồn để khắc phục một lỗi cấu hình.

## 7. Kết quả kiểm tra trong phiên sửa ngày 08/12/2026

| Kiểm tra | Kết quả và giới hạn |
|---|---|
| Toàn bộ backend sau ghép chăm sóc | 150 passed, 1 skipped; dữ liệu SQLite riêng và Telegram giả |
| Migration | Chạy upgrade từ schema cũ, chạy lại head, giữ nguyên tài khoản mẫu; sinh SQL PostgreSQL offline thành công |
| 8 ca AI tích hợp mới | Các assertion đạt: context, video, live, callback, escalation/recovery, retry và không lộ grant |
| Tách riêng 5 ca AI gateway không dùng event loop | 5 passed, exit code 0 |
| Nhóm API/live/escalation/Telegram của AI | Pytest báo 83 passed; tiến trình Windows có lỗi lúc thoát `0xC0000008` trong harness hiện tại |
| Đối chiếu mã AI chưa sửa | Cùng nhóm 75 ca trên mã gốc cũng báo passed rồi gặp cùng lỗi Windows lúc thoát; không coi đây là kiểm chứng kết thúc tiến trình sạch |
| Toàn bộ AI | 320 passed, 57 skipped, 1 failed: thiếu driver `psycopg`; các ca PostgreSQL bị skip vì thiếu `pgserver` |
| Model thật với video URFD mẫu | Chạy CPU thành công, 100 frame, 6 predictions, 1 `CONFIRMED_FALL`; xuất MP4/JSON vào thư mục tạm, exit code 0; không gửi Telegram |
| Frontend sau ghép chăm sóc | 25 tests passed; lint, typecheck và production build thành công |
| Cổng OWNER với ứng dụng AI thật | Khởi tạo model thật, không fallback; cả bốn trang trả HTML thành công; runtime SQLite tạm và backend xác thực giả, không gửi Telegram |
| Telegram thật / toàn bộ stack với PostgreSQL đang chạy | Chưa xác nhận trực tiếp trong phiên này do giới hạn kết nối của môi trường chạy lệnh |

Môi trường kiểm thử của phiên làm việc bị kẹt ở TCP self-pipe của `asyncio` Windows.
Các phép thử offline dùng harness tạm thay self-pipe bằng named pipe; không thay đổi asyncio/network
trong mã ứng dụng. Lỗi thoát Windows được đối chiếu với mã gốc, vẫn cần kiểm tra lại trên terminal máy chạy demo.
SQLAlchemy cần cho runtime SQLite AI đã được bổ sung từ bản cài sẵn trên máy. Vẫn cần sync môi trường AI
đúng `uv.lock` khi có mạng để bổ sung các dependency PostgreSQL/dev còn thiếu.

Không diễn giải các kết quả này thành cam kết đã kiểm chứng giao nhận Telegram thật.
Sau khi chạy lệnh ở mục 3 trên terminal máy, thực hiện bảng kiểm tra ở mục 5 trước buổi demo.

## 8. Sửa liên kết trùng ngày 09/12/2026

- Trước đây mọi IntegrityError lúc liên kết bị trả thành câu “Tài khoản Telegram này đã được liên kết”,
  trong khi tài khoản web đang đăng nhập có thể chưa liên kết. Luồng mới kiểm tra tài khoản đang giữ chat,
  báo rõ trạng thái và yêu cầu xác nhận chuyển có chữ ký, gắn với đúng chat, mã dùng một lần và hạn 15 phút.
- Bổ sung gửi tin kiểm tra cho OWNER trên web, giới hạn một lần mỗi 20 giây. Thành công chỉ được báo
  khi provider xác nhận nhận tin; đây không phải kiểm tra worker hoặc bộ nhận diện.
- Khi chủ nhóm chưa liên kết hoặc bot chưa cấu hình, hàng đợi cảnh báo AI giữ nguyên số lần thử gửi.
  Lỗi ở lượt gửi cảnh báo AI không chặn worker xử lý nhắc thuốc.
- 159 backend tests passed, 1 skipped; gồm chuyển/hủy/hết hạn/sai chat/sai chữ ký, gửi thử,
  định tuyến cả thuốc và té ngã sau chuyển, và lỗi riêng của lượt gửi AI.
- 25 frontend tests passed; lint, typecheck và production build thành công. Không sửa tệp trong `AI/`.
- Chưa xác nhận Telegram thực hoặc database PostgreSQL hiện tại: kết nối mạng/socket của môi trường
  chạy lệnh bị giới hạn. Các phép thử dùng database riêng và Telegram giả, không gửi tin tới người thật.
