# FallGuard AI 2.1 — Gọi video một chạm (One-Tap Video Call)

> Mọi con số dưới đây đến từ lần chạy thật: `pytest` và `scripts/call_smoke_test.py`.
> Telegram luôn bị tắt khi chạy các lần thử này.

## 1. Tóm tắt

Khi hệ thống xác nhận một cú ngã, người chăm sóc bấm **📹 Gọi video** trên dashboard (hoặc nút trong tin Telegram).
Thiết bị đặt trong phòng (máy tính bảng hoặc laptop mở trang `/home`) **đổ chuông**; người ở nhà bấm **Trả lời** thì
hai bên nói chuyện và nhìn thấy nhau. Cuộc gọi dùng **WebRTC** (video và âm thanh đi trực tiếp giữa hai trình duyệt),
tín hiệu đi qua WebSocket của FastAPI có sẵn. Không thêm phụ thuộc Python nào và không cần dịch vụ bên ngoài.

| Kết quả | Số liệu |
| --- | --- |
| Test tự động mới | **49** (`tests/test_calls.py`), toàn bộ suite **238/238** pass; bộ test dùng thread chạy lặp 5 lần đều pass |
| Bấm thật bằng Edge headless, WebRTC thật, camera/mic giả | smoke **32/32** (chạy 3 lần), stress **23/23** (chạy 3 lần), khởi động lại server giữa cuộc gọi **7/7** |
| Lint mã mới | sạch (repo vẫn còn 14 lỗi cũ ở test cũ và `timing_analysis.py`) |

## 2. Vì sao WebRTC tự xây thay vì LiveKit

| Tiêu chí | WebRTC trên FastAPI (đã chọn) | LiveKit |
| --- | --- | --- |
| Thành phần mới | Không | Một server LiveKit riêng, SDK, thư viện cấp token |
| Phù hợp dashboard không có bước build | Có | Cần nạp SDK từ CDN hoặc thêm bước build |
| Kiểm thử ngoại tuyến | Có, kể cả WebRTC thật giữa hai tab | Cần server chạy kèm |
| Nhiều người tham gia, ghi hình, mở rộng | Không (chỉ 2 bên) | Có |

Cuộc gọi chỉ có hai bên nên WebRTC thuần là đủ. Logic gọi nằm trong gói `calls/` riêng, nên khi cần nhiều
người hoặc ghi hình có thể thay tầng media bằng LiveKit mà không đụng phần phát hiện ngã.

## 3. Luồng hoạt động

```text
Ngã được xác nhận ──► Telegram (nút 📹) và dashboard (nút 📹 Gọi video)
Người chăm sóc bấm ──► POST /v1/calls ──► cuộc gọi RINGING
                         │
                         ├─► /home (thiết bị trong phòng) đổ chuông, hiện Trả lời / Từ chối
                         │
Người ở nhà bấm Trả lời ─► POST /accept ──► ACTIVE ──► bật camera + mic, trao offer/answer/ICE qua WebSocket
                         │
                         └─► 2 bên kết nối WebRTC, đồng hồ chạy ──► Kết thúc ──► ENDED (lưu thời lượng)

Không ai trả lời sau 45 s ─► MISSED ─► tin Telegram "không trả lời" ─► leo thang cảnh báo VẪN chạy tiếp
Người ở nhà từ chối ───────► DECLINED ─► tin Telegram "đã từ chối" ─► leo thang vẫn chạy tiếp
```

Trạng thái cuộc gọi: `RINGING → ACTIVE → ENDED`, hoặc `DECLINED`, `MISSED`, `CANCELLED`, `FAILED`. Trạng thái cuối là bất biến.
Mỗi cuộc gọi được lưu vào bảng SQLite `calls` (ai gọi, lúc nào, kết quả, thời lượng, đã có video chưa).

![Trang cuộc gọi lúc đã kết nối](img/video_call_connected.png)

## 4. Quyền riêng tư và bảo mật

API của dự án chưa có đăng nhập, mà cuộc gọi lại mở camera và mic, nên phần này được làm chặt:

- **Đồng ý của người ở nhà:** camera và mic chỉ được xin và bật **sau khi bấm Trả lời**. Không có tự trả lời. Trang `/home`
  hiển thị câu cam kết này. Test bấm thật kiểm tra trang chờ không hề yêu cầu media.
- **Không ghi hình, không ghi âm.** Chỉ lưu nhật ký cuộc gọi (thời điểm, kết quả, thời lượng).
- **Ai được bắt đầu cuộc gọi:** (a) người vận hành có `X-API-Key` khi đặt `FALLGUARD_API_KEY`, hoặc, nếu chưa đặt khóa, chỉ máy
  chạy server (loopback); (b) người chăm sóc ở xa dùng **start token** trong link Telegram, ký bằng HMAC, hết hạn sau 30 phút và
  **chỉ hợp lệ cho đúng một sự kiện**.
- **Ai được vào cuộc gọi:** mỗi bên cầm **join token** ký sẵn, gắn với đúng một cuộc gọi và một vai trò (`caregiver` hoặc `home`),
  hết hạn sau 60 phút. Chỉ vai trò `home` mới được Trả lời hoặc Từ chối.
- **Thiết bị trong phòng:** xác thực bằng `FALLGUARD_HOME_DEVICE_TOKEN`; nếu chưa đặt thì chỉ chấp nhận máy chạy server.
- Token nằm ở **phần fragment của URL** (`#t=…`) nên không gửi tới server trong dòng request và không rò qua Referer.
- Chỉ một người cho mỗi vai trò: mở cuộc gọi ở cửa sổ thứ hai sẽ đẩy cửa sổ cũ ra.
- Tin nhắn tín hiệu giới hạn 64 KB và chỉ chuyển tiếp bốn loại (`offer`, `answer`, `ice`, `ready`), và chỉ khi cuộc gọi đang `ACTIVE`.
- STUN mặc định **rỗng** để không bên thứ ba nào thấy địa chỉ IP; bật khi cần qua `calls.stun_urls`. TURN lấy từ biến môi trường, không nằm trong YAML.

## 5. Các file mới và thay đổi

| File | Vai trò |
| --- | --- |
| `calls/tokens.py` | Token ký HMAC-SHA256, có loại, chủ thể, vai trò, hạn dùng |
| `calls/manager.py` | Máy trạng thái cuộc gọi, timeout đổ chuông và thời lượng tối đa, nhật ký |
| `calls/rooms.py` | Phòng WebSocket hai vai trò và kênh thiết bị, gửi tin an toàn giữa các thread |
| `api/calls.py` | Route REST, WebSocket tín hiệu, WebSocket thiết bị; `/call/{id}` và `/home` chuyển hướng về HealthGuard |
| `../FE/components/fallguard/home-device-page.tsx` | Trang cuộc gọi và thiết bị trong phòng native trong HealthGuard |
| `api/store.py` | Bảng `calls` (tạo tự động, không cần migrate thủ công) |
| `notifications/alerts.py`, `telegram.py` | Nút 📹 dạng URL, tin "cuộc gọi không được trả lời" |
| `../FE/components/fallguard/overview-page.tsx` | Nút Gọi video trên banner cảnh báo, trạng thái cuộc gọi, nhật ký, số thiết bị online |
| `configs/risk_v1.yaml` | Mục `calls` (`enabled: true`); các config cũ giữ `calls` tắt |
| `tests/test_calls.py`, `scripts/call_smoke_test.py` | 41 test và kịch bản bấm thật 32 bước |

API mới: `POST /v1/calls`, `POST /v1/calls/{id}/accept|decline|hangup`, `GET /v1/calls/{id}`, `GET /v1/calls/{id}/ice`,
`GET /v1/calls/history`, `GET /v1/calls/status`, `WS /v1/calls/ws`, `WS /v1/calls/device/ws`. Hai URL cũ `/home`, `/call/{id}` chỉ chuyển hướng tới giao diện HealthGuard.

## 6. Kiểm thử

**41 test tự động** gồm: token (giả mạo, hết hạn, sai loại, sai chủ thể, sai vai trò), máy trạng thái (mọi chuyển trạng thái hợp lệ
và bất hợp lệ, trùng sự kiện, bận, hết giờ), kiểm soát truy cập (loopback, API key, start token), tín hiệu WebSocket (chỉ chuyển
tiếp khi đã trả lời, chặn loại tin lạ, thay socket cũ, mất cả hai phía), kênh thiết bị (nhận cuộc gọi, nhận cuộc gọi đến muộn,
xác thực), cuộc gọi nhỡ vẫn leo thang, nút Telegram (chỉ khi có URL https công khai) và lịch sử còn sau khi khởi động lại.

**32 bước bấm thật** (`scripts/call_smoke_test.py`, Edge headless với camera và mic giả của Chrome, RTP thật giữa hai tab):

| Nhóm | Đã kiểm chứng |
| --- | --- |
| Chuẩn bị | Trang `/home` kết nối, hiển thị cam kết đồng ý; dashboard thấy thiết bị online |
| Gọi | Banner ngã → bấm 📹 → mở tab cuộc gọi → thiết bị đổ chuông → trang chờ chưa bật camera |
| Kết nối | Trả lời → `RTCPeerConnection` đạt `connected` ở **cả hai phía** → cả hai nhận video và khung hình tiếp tục tiến lên |
| Điều khiển | Tắt mic, tắt camera, "Đã kiểm tra" trong cuộc gọi làm banner dashboard chuyển sang đã xử lý |
| Kết thúc | Cả hai trang báo `ENDED`; lịch sử lưu thời lượng và media; nhật ký trên dashboard hiện cuộc gọi |
| Từ chối | `DECLINED`, người chăm sóc được báo cảnh báo vẫn chưa xác nhận |
| Liên kết giả | Bị từ chối với thông báo rõ ràng |
| Console | Không có lỗi JavaScript trên trang nào |

Trong lúc chạy, bài thử bắt được hai lỗi **của script kiểm tra** (không phải của sản phẩm): DevTools bỏ phần `#t=` của URL khi mở tab,
và các tab cũ còn mở làm số thiết bị online khác 1. Cả hai đã sửa; script nay tự đóng tab khi xong. Một lần chạy khác tình cờ có 3 thiết bị
online cùng lúc và cuộc gọi vẫn kết nối đúng (thiết bị bấm Trả lời trước thắng, các thiết bị còn lại tự ngừng đổ chuông).

## 6b. Kiểm tra độ ổn định

`scripts/call_stress_test.py` lặp cả cuộc gọi và cố ý làm hỏng nó. Ba lượt chạy liên tiếp trên cùng một server (10 + 5 + 5 chu kỳ, tổng **20 cuộc gọi liên tiếp**) đều đạt 23/23;
thời gian từ lúc bấm Trả lời đến khi nối được video là **0,3–1,3 giây**; sau mỗi cuộc gọi camera và mic đều được nhả và không còn cuộc gọi nào bị kẹt.

| Tình huống xấu | Kết quả |
| --- | --- |
| Người chăm sóc tải lại trang giữa cuộc gọi | Tự nối lại, phía kia thương lượng lại, video chạy lại hai chiều, cuộc gọi vẫn `ACTIVE` |
| Thiết bị trong phòng tải lại trang giữa cuộc gọi | Như trên |
| Rớt WebSocket tín hiệu ở **cả hai phía cùng lúc** | Cả hai tự nối lại; video không bị gián đoạn |
| Người ở nhà kết thúc cuộc gọi | Người chăm sóc thấy `ENDED`, lịch sử ghi `hangup:home` |
| Người chăm sóc hủy khi đang đổ chuông | Phòng ngừng đổ chuông ngay, ghi `CANCELLED` |
| Không ai trả lời | `MISSED` sau đúng thời gian chờ (8,8 giây với cấu hình thử 8 giây); phòng ngừng đổ chuông; camera chưa từng bật |
| Bấm Trả lời ba lần liên tiếp | Vẫn đúng một cuộc gọi hoạt động |
| Hai thiết bị cùng đổ chuông | Một thiết bị trả lời thì thiết bị kia tự ngừng đổ chuông |
| **Khởi động lại server giữa cuộc gọi** | Lịch sử ghi `FAILED/server_restart`, server không còn cuộc gọi mở, hai trang cũ tự dừng với thông báo rõ ràng và **nhả camera/mic** |

Việc chạy lặp phát hiện và sửa 8 lỗi thật (đều đã có test hoặc kịch bản chạy lại để chứng minh):

1. Thiết bị tải lại trang làm server gửi `peer_left` oan khi socket mới vào trước socket cũ đóng.
2. Cuộc gọi kẹt mãi ở `RINGING/ACTIVE` sau khi server khởi động lại. Nay được đóng lúc khởi động.
3. Bộ nhớ giữ mọi cuộc gọi đã xong. Nay dọn sau 1 giờ (lịch sử vẫn nằm trong cơ sở dữ liệu).
4. Gửi Telegram "không trả lời/từ chối" chạy ngay trong request, có thể chặn nút Từ chối tới 8 giây. Nay chạy nền và lỗi Telegram không làm hỏng cuộc gọi.
5. Bấm Trả lời hai lần liên tiếp gây lỗi giả.
6. Trang không tự nối lại tín hiệu khi WebSocket rớt.
7. **Mất WebSocket cả hai phía làm cuộc gọi `FAILED` ngay**, dù video đi trực tiếp giữa hai trình duyệt. Nay có thời gian chờ nối lại 15 giây (`calls.reconnect_grace_seconds`).
8. **Camera và mic vẫn bật sau khi cuộc gọi lỗi** (token hết hạn, cuộc gọi không còn tồn tại). Nay mọi đường lỗi đều nhả media.

Log server của các lượt chạy lặp có 5 traceback `ConnectionResetError [WinError 10054]` trong phần dọn socket của asyncio trên Windows (do script đóng tab đột ngột).
Không có dòng nào từ code FallGuard; đây là nhiễu đã biết của Windows, không phải lỗi tính năng.

> Cuộc gọi cũng đã được kiểm chứng trên **PostgreSQL** (smoke 32/32, bảng `calls` có khóa ngoại tới `events`); xem `08_database_chat_vi.md`.

## 7. Cách dùng

```powershell
# 1. Chạy hệ thống (đã bật calls trong risk_v1.yaml)
fallguard serve --config configs/risk_v1.yaml --checkpoint artifacts/urfd_activity_v1/best.pt --open

# 2. Trên máy tính bảng/laptop trong phòng: mở http://<máy-server>:8000/home, bấm "Bật chuông & sẵn sàng", để trang mở.
# 3. Khi có cảnh báo ngã: bấm "📹 Gọi video" trên banner dashboard. Người ở nhà bấm "Trả lời".
```

Biến môi trường (xem `.env.example`):

| Biến | Tác dụng |
| --- | --- |
| `FALLGUARD_CALLS_SECRET` | Khóa ký token; nếu bỏ trống dùng khóa ngẫu nhiên mỗi lần chạy (link hết hiệu lực khi server khởi động lại) |
| `FALLGUARD_API_KEY` | Bắt buộc `X-API-Key` cho thao tác của người vận hành. **Nên đặt khi chạy sau reverse proxy**, vì khi đó mọi client đều trông như loopback |
| `FALLGUARD_HOME_DEVICE_TOKEN` | Mã cho thiết bị trong phòng (nhập một lần ở trang `/home`, hoặc mở `/home#d=<mã>`) |
| `FALLGUARD_PUBLIC_URL` | Địa chỉ **https** công khai của server; chỉ khi có biến này tin Telegram mới có nút 📹 |
| `FALLGUARD_TURN_URL`, `_USERNAME`, `_CREDENTIAL` | Máy chủ TURN (ví dụ Coturn) khi hai đầu ở mạng khác nhau và không kết nối trực tiếp được |

## 8. Giới hạn và việc chưa làm

- **Camera/mic cần HTTPS ngoài localhost.** Trình duyệt chỉ cho `getUserMedia` ở trang `https://` hoặc `localhost`. Máy tính bảng truy cập
  `http://192.168.x.x:8000/home` sẽ **không bật được camera**. Cần reverse proxy HTTPS (Caddy, nginx), chứng chỉ cục bộ (mkcert) hoặc một
  tunnel có HTTPS. Đây là điều kiện bắt buộc khi triển khai thật và **chưa được thử** trong phiên này.
- **Chưa thử qua mạng khác nhau:** các bài thử chạy trên một máy (ứng viên ICE kiểu host). STUN/TURN có cấu hình và có test cho phần cấp
  cấu hình, nhưng **chưa kiểm chứng đường truyền qua NAT thật**.
- **Chưa thử thiết bị thật:** chỉ dùng camera/mic giả của Chrome, trên Edge headless. Chưa thử Chrome, Firefox, Safari, điện thoại hay
  máy tính bảng thật, và chưa nghe chất lượng âm thanh thật.
- **Nút 📹 trong Telegram chưa thử với Telegram thật.** Nút là URL nên cần `FALLGUARD_PUBLIC_URL` dạng https công khai; chỉ kiểm tra phần tạo
  nút và token. Telegram không thể tự gọi video, nên nút chỉ mở trang cuộc gọi.
- **Không có thông báo đẩy khi trang đóng:** thiết bị trong phòng phải giữ `/home` mở. Đổ chuông cần bấm "Bật chuông" một lần vì trình
  duyệt chặn âm thanh tự phát. Push (FCM, APNs, PWA) và tự trả lời có đồng ý trước là việc của đợt sau.
- Chỉ hai bên mỗi cuộc gọi, một cuộc gọi tại một thời điểm, chưa có nhiều người chăm sóc cùng vào.
- Trang gọi chỉ thử nối lại tín hiệu khoảng 37 giây. Nếu server tắt lâu hơn thì trang dừng, nhả camera/mic và yêu cầu tải lại.
- Token tín hiệu WebSocket nằm trong query string nên có thể xuất hiện trong log truy cập của proxy; hạn dùng ngắn giảm rủi ro này.
- API vẫn chưa có hệ thống đăng nhập đầy đủ; cuộc gọi chỉ được bảo vệ bằng cơ chế token và khóa nói trên.
