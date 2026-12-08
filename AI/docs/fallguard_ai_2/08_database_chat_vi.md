# FallGuard AI 2.1 — Database PostgreSQL, Ask FallGuard và biểu đồ phân tích

> Mọi con số dưới đây đến từ lần chạy thật (`pytest`, `scripts/insights_ui_test.py`, `scripts/call_smoke_test.py`).
> **Docker chưa chạy được trên máy này cho tới khi khởi động lại Windows** (xem §3). Phần Docker mới được kiểm tra ở mức file
> cấu hình; mã và schema đã được kiểm chứng trên một PostgreSQL 16 thật chạy không cần Docker (§7).

## 1. Tóm tắt

| Hạng mục | Kết quả |
| --- | --- |
| Database | Thiết kế lại thành **9 bảng chuẩn hóa** có khóa ngoại, ràng buộc CHECK, chú thích và 3 view; chạy trên **PostgreSQL 16** (Docker) và SQLite (mặc định, test) bằng **một** bộ mã |
| Docker | `docker-compose.yml` (PostgreSQL 16 + Adminer), `db/schema.sql`, script cài đặt/khởi chạy. Docker Desktop **đã cài**; còn **khởi động lại máy** để WSL2 hoạt động |
| Ask FallGuard | Chatbot trong dashboard, tiếng Việt và tiếng Anh, truy vấn database thật, kèm thẻ sự kiện, liên kết mở đúng sự kiện và biểu đồ |
| Biểu đồ | Trang **Phân tích** (6 biểu đồ), trang **chi tiết sự kiện** (diễn biến quanh cú ngã, chuyển động), biểu đồ 24 giờ ngay trên dashboard |
| Giao diện | Một khung chung (thanh điều hướng, trạng thái, chân trang) cho **cả 6 trang**, kiểm tra bằng số đo hình học thật |
| Kiểm thử | **368 test pass**; bài bấm thật trên giao diện **35/35** (3 lần liên tiếp) trên PostgreSQL; gọi video **32/32** trên PostgreSQL |

## 2. Thiết kế database

Trước đây mọi thứ nằm trong một bảng `events` phẳng với JSON dạng chuỗi và các cột phản hồi/xác nhận gộp chung. Nay được tách theo thực thể:

```mermaid
erDiagram
    cameras ||--o{ events : "camera_id"
    persons ||--o{ events : "person_id"
    events ||--o| event_acknowledgements : "ai xử lý (first wins)"
    events ||--o{ event_feedback : "kết luận người duyệt"
    events ||--o{ event_samples : "telemetry quanh cú ngã"
    events ||--o{ escalation_log : "mỗi lần nhắc lại"
    events ||--o{ calls : "cuộc gọi video"
    schema_migrations {
        int version PK
        text name
    }
```

| Bảng | Vai trò | Điểm đáng chú ý |
| --- | --- | --- |
| `cameras`, `persons` | Dữ liệu tham chiếu | Tự tạo khi có sự kiện mới; chỉ mã giả danh, không dữ liệu sinh trắc |
| `events` | Một dòng cho mỗi cảnh báo ngã | `risk_score` là **cột riêng** (truy vấn/sắp xếp được); `evidence`, `details` là **JSONB**; CHECK ràng buộc `state` và `risk_level` |
| `event_acknowledgements` | Ai đã xử lý | Khóa chính là `event_id` nên **tối đa một dòng**: người xử lý đầu tiên thắng, đảm bảo bằng database |
| `event_feedback` | Kết luận của người duyệt | Giữ **lịch sử**; kết luận mới nhất được dùng |
| `event_samples` | Telemetry từng khung quanh cú ngã | Khóa `(event_id, t_ms)`; có `pose_motion`, `activity`, xác suất, điểm rủi ro; **ON DELETE CASCADE** |
| `escalation_log` | Mỗi lần nhắc lại | Mức leo thang = `MAX(step)` |
| `calls` | Nhật ký cuộc gọi video | Khóa ngoại tới `events`; không lưu media |
| `schema_migrations` | Phiên bản schema | Ghi `version = 1` |

Ba view dành cho người xem trực tiếp trong Adminer/psql: `v_event_overview` (sự kiện + xác nhận + kết luận + leo thang + số cuộc gọi),
`v_unacknowledged_events` và `v_daily_summary`.

**Một nguồn sự thật.** `src/fallguard/db/schema.py` (SQLAlchemy) tạo bảng cho cả PostgreSQL lẫn SQLite. `db/schema.sql` (file Docker nạp ở lần khởi động
đầu) và tài liệu này được **sinh ra** từ đó (`fallguard db schema > db/schema.sql`); một test thất bại nếu hai bản lệch nhau.

**Nâng cấp dữ liệu cũ.** Mở một file `runtime/fallguard.db` của bản cũ sẽ tự nâng cấp tại chỗ (bản cũ được giữ nguyên dưới tên `events_legacy_v0`, `calls_legacy_v0`).
Để chuyển sang PostgreSQL: `fallguard db import-legacy runtime/fallguard.db --url <postgres-url>` (chỉ đọc file nguồn).

## 3. Docker và kết nối

Trạng thái thực tế trên máy này:

| Bước | Trạng thái |
| --- | --- |
| Docker Desktop 4.100.1 (Engine 29.9.3, Compose v5.7.1) | **Đã cài** bằng `winget` |
| WSL 3.0.5 và Virtual Machine Platform | **Đã cài** |
| `docker-compose.yml` | **Hợp lệ** (`docker compose config` thành công) |
| Engine Docker | **Chưa chạy**: Windows báo *"Changes will not be effective until the system is rebooted"* |

**Bạn cần làm một lần:** khởi động lại Windows → mở **Docker Desktop**, chấp nhận điều khoản, đợi "Engine running" → chạy:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\db_up.ps1
```

Script khởi động container, chờ trạng thái healthy, tạo schema và in cách kết nối. Hoặc thủ công:

```powershell
docker compose up -d                 # PostgreSQL 16 + Adminer
$env:FALLGUARD_DATABASE_URL = "postgresql+psycopg://fallguard:fallguard_dev_password@127.0.0.1:5432/fallguard"
fallguard db status                  # kiểm tra kết nối
fallguard serve --config configs/risk_v1.yaml --open
```

| Cái gì | Ở đâu |
| --- | --- |
| Duyệt dữ liệu bằng giao diện web | <http://127.0.0.1:8081> (Adminer: System *PostgreSQL*, Server `db`) |
| PostgreSQL | `127.0.0.1:5432`, user/mật khẩu/DB lấy từ `.env.example` (mặc định `fallguard`) |
| Dữ liệu | Volume `fallguard-pgdata` (giữ nguyên khi `docker compose down`; xóa bằng `down -v`) |

Cổng chỉ mở trên `127.0.0.1`. **Hãy đổi mật khẩu mặc định** trước khi đưa ra ngoài máy.

Nếu cần cài lại Docker trên máy khác: `scripts/install_docker.ps1` (chạy với quyền admin). Nếu Docker không khả dụng, `scripts/dev_postgres.py` chạy một PostgreSQL 16 thật không cần Docker.
Dữ liệu demo: `scripts/seed_demo_data.py --url <url>` (bắt buộc chỉ định `--url` để không bao giờ ghi nhầm vào dữ liệu thật).

## 4. Ask FallGuard

Chatbot nằm trong dashboard (và toàn màn hình ở `/ask`, và trên mỗi trang sự kiện). Câu trả lời lấy từ **database thật**, kèm liên kết mở đúng sự kiện.

| Câu hỏi | Hệ thống làm gì |
| --- | --- |
| "Show me all high-risk events today." | Đếm và liệt kê sự kiện `risk_level = HIGH` kể từ nửa đêm, kèm thẻ có link `/event/<id>` và biểu đồ điểm rủi ro |
| "Why was this alert triggered?" | Trích điểm rủi ro, các yếu tố có điểm, ghi chú xác minh và biểu đồ yếu tố của sự kiện (dùng sự kiện đang xem, không cần gõ mã) |
| "Was the person moving before the fall?" | Đọc `event_samples`, lấy 10 giây trước lúc ngã bắt đầu, so chuyển động với ngưỡng đứng yên của chính hệ thống và vẽ biểu đồ |
| "Which event has not been acknowledged?" | Liệt kê sự kiện không có dòng xác nhận, kèm thời gian đã chờ và số lần nhắc lại |
| "Summarize the last 24 hours." | Tổng số, nguy cơ cao, chưa xác nhận, cảnh báo giả, thời gian phản hồi, giờ đông nhất, cuộc gọi; kèm biểu đồ cột chồng |

Hỗ trợ tiếng Việt có hoặc không dấu ("Sự kiện nào chưa được xác nhận?"). Hiểu các khoảng thời gian: hôm nay, hôm qua, N giờ/ngày qua, tuần này, tuần trước, tháng này.

**Cách hoạt động và vì sao an toàn.** Câu hỏi được đưa về một *ý định* cộng tham số (khoảng thời gian, mức rủi ro, camera, mã sự kiện), rồi chạy các truy vấn **cố định, có tham số hóa**. Chữ người dùng gõ
**không bao giờ được ghép vào SQL**, nên chatbot không thể sửa hay xóa dữ liệu; test thử các chuỗi như `'; DROP TABLE events; --` và xác nhận số dòng của mọi bảng không đổi.
**Đây là bộ phân tích theo quy tắc, không phải mô hình ngôn ngữ**: câu diễn đạt lạ sẽ nhận được gợi ý câu hỏi mẫu thay vì một câu trả lời bịa.

**Trung thực với dữ liệu thiếu.** Nếu một sự kiện không có telemetry (cũ, hoặc quá ngắn), chatbot nói *"tôi chưa thể kết luận"* kèm lý do. Trường hợp thật đã gặp: clip demo `fall-19` dài 3 giây nên cú ngã bắt đầu ngay khi cửa sổ phân tích đầu tiên vừa đầy,
không có đoạn "trước khi ngã" để đo.

## 5. Chuyển động trước khi ngã (telemetry)

Số đo `pose_motion` (độ dịch chuyển trung vị của các khớp giữa hai bước dự đoán) nay được tính **liên tục**, không chỉ khi đang có ứng viên ngã. Phiên giám sát lưu một bộ đệm 30 giây trước và 60 giây sau mỗi cú ngã vào `event_samples`
(cả phiên live lẫn video tải lên). Phân loại dùng đúng ngưỡng của state machine: dưới **0,012** là đứng yên, từ **0,03** trở lên là hoạt động; ở giữa là chuyển động nhẹ.

## 6. Biểu đồ và giao diện đồng đều

| Trang | Nội dung |
| --- | --- |
| `/` Tổng quan | Giữ nguyên các khối cũ, thêm khung chat và biểu đồ 24 giờ |
| `/ask` | Chat toàn màn hình, giải thích cách hoạt động và an toàn dữ liệu |
| `/analytics` | 6 chỉ số, sự kiện theo giờ/ngày (cột chồng theo mức rủi ro), phân bố rủi ro, thời gian phản hồi, kết luận người duyệt, kết quả cuộc gọi, sự kiện rủi ro cao nhất; chọn 24 giờ / 7 ngày / 30 ngày |
| `/event/<id>` | Diễn biến xác suất và điểm rủi ro quanh cú ngã, chuyển động trước khi ngã, lý do, thông tin, ảnh bằng chứng, nút xác nhận, chat có sẵn ngữ cảnh |
| `/home`, `/call/<id>` | Trang thiết bị tại nhà và cuộc gọi video, nay dùng cùng khung |

![Phân tích](img/db_analytics.png)
![Chi tiết sự kiện](img/db_event.png)

Biểu đồ là SVG tự vẽ (không thư viện ngoài, không bước build): co giãn theo độ rộng thật nên chữ luôn đọc được, trục số tròn (số nguyên khi là số đếm), có chú giải và tooltip, cột có thể bấm để mở sự kiện.
Con số trên biểu đồ và trong câu trả lời của chatbot dùng **chung một hàm tính** nên luôn khớp nhau.

**Đồng đều được đo, không chỉ nhìn.** Bài kiểm tra bấm thật đo hình học trên cả 6 trang: logo cùng vị trí `[53, 23, 173, 42]`, thanh trên cùng cùng kích thước, cùng phông, cùng chân trang, đúng mục điều hướng được tô sáng,
thanh trạng thái ghi rõ database đang nối (*PostgreSQL*), và không trang nào cuộn ngang ở màn hình 390 px.

## 7. Kiểm chứng

| Kiểm tra | Kết quả |
| --- | --- |
| Toàn bộ test | **368 pass**, 2 bỏ qua có chủ đích (kiểm tra khóa ngoại chỉ áp dụng cho PostgreSQL) |
| 238 test cũ chạy trên store mới | **Toàn bộ pass** không sửa test (kể cả nâng cấp file SQLite cũ tại chỗ) |
| Test hợp đồng database | Cùng một bộ chạy trên **SQLite bộ nhớ, SQLite file và PostgreSQL 16 thật**, mỗi test trong schema riêng |
| `db/schema.sql` | Chạy trên PostgreSQL thật đúng như Docker sẽ chạy; app gắn vào được và 3 view trả đúng kết quả |
| Giao diện bấm thật (Edge headless, nối PostgreSQL) | **35/35**, chạy 3 lần liên tiếp. Đối chiếu SQL trực tiếp: số sự kiện cao rủi ro hôm nay (chat = SQL), số sự kiện chưa xác nhận (thẻ = SQL), tổng sự kiện (KPI = API = SQL), tổng cột chồng = KPI |
| Gọi video trên PostgreSQL | **32/32**; bảng `calls` ghi `ENDED`, thời lượng, `media_connected`; khóa ngoại được thực thi |

Việc kiểm chứng bắt được và sửa **8 lỗi thật**, trong đó đáng kể nhất:

1. **Lệch múi giờ trên SQLite**: một thời điểm không phải UTC bị lưu theo giờ địa phương rồi đọc lại như UTC (lệch 7 giờ trên máy UTC+7). Nay mọi thời điểm được chuẩn hóa về UTC, có test hồi quy cho cả ba backend.
2. **Kết nối tới database tắt treo hơn 2 phút** trên Windows. Nay có `connect_timeout` mặc định 10 giây.
3. Câu "Which event has not been acknowledged?" bị nhận nhầm thành danh sách thường (nhận diện phủ định bằng regex).
4. Biểu đồ nhỏ có chữ trục cao khoảng 5 px; biểu đồ tròn một nhóm thành đĩa đặc; trục ghi "5, 4, 3, 1, 0"; nhãn cột khó hiểu; trục thời gian kéo dài hơn dữ liệu.
5. Logo lệch 7 px khi chuyển trang vì thanh cuộn xuất hiện/biến mất (nay `scrollbar-gutter: stable`).
6. File giao diện không có `Cache-Control` nên sau nâng cấp có thể hiện bản cũ (nay `no-cache`, kiểm tra lại bằng ETag).

## 8. Giới hạn

- **Docker chưa được chạy thật** trên máy này. Cần khởi động lại Windows; sau đó chạy `scripts/db_up.ps1` và bộ test với `FALLGUARD_TEST_DATABASE_URL` trỏ vào container để xác nhận.
- Chatbot là bộ phân tích theo quy tắc: hiểu tốt các mẫu câu đã liệt kê nhưng không hiểu mọi cách diễn đạt tự do. Chưa có mô hình ngôn ngữ.
- Chuyển động trước khi ngã chỉ có với sự kiện được ghi **sau** khi tính năng này có mặt, và cần đủ đoạn trước cú ngã (clip demo 3 giây thì không đủ). Dữ liệu demo trong ảnh chụp là dữ liệu **tổng hợp** (`scripts/seed_demo_data.py`), không phải kết quả đo thật.
- Ngưỡng 0,012 / 0,03 là quy ước của hệ thống, chưa được hiệu chỉnh trên dữ liệu có nhãn.
- API vẫn chưa có đăng nhập; chatbot chỉ đọc nhưng ai truy cập được API đều xem được dữ liệu sự kiện.
- Chỉ kiểm tra trên Edge headless; chưa thử Chrome, Firefox, Safari hay điện thoại thật.
