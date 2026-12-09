"use client";

import { BellRing, ExternalLink, RefreshCw, Send, ShieldCheck } from "lucide-react";
import { useState } from "react";
import { useAuth } from "@/components/auth-provider";
import { Button, ErrorNotice, PageHeader, SuccessNotice, TextareaField } from "@/components/ui";
import { authApi, getErrorMessage } from "@/lib/api";
import type { TelegramLink } from "@/lib/types";

export function NotificationsPage() {
  const { user, refresh } = useAuth();
  const isOwner = user?.current_group?.role === "OWNER";
  const [link, setLink] = useState<TelegramLink | null>(null);
  const [error, setError] = useState("");
  const [creating, setCreating] = useState(false);
  const [checking, setChecking] = useState(false);
  const [testing, setTesting] = useState(false);
  const [deliveryNotice, setDeliveryNotice] = useState("");

  async function createLink() {
    if (creating || checking || testing) return;
    setCreating(true);
    setLink(null);
    setError("");
    setDeliveryNotice("");
    try {
      setLink(await authApi.createTelegramLink());
    } catch (caught) {
      setError(getErrorMessage(caught));
    } finally {
      setCreating(false);
    }
  }

  async function checkConnection() {
    if (checking || creating || testing) return;
    setChecking(true);
    setError("");
    try {
      await refresh();
      setLink(null);
    } catch (caught) {
      setError(getErrorMessage(caught));
    } finally {
      setChecking(false);
    }
  }

  async function testDelivery() {
    if (testing || creating || checking) return;
    setTesting(true);
    setError("");
    setDeliveryNotice("");
    try {
      const result = await authApi.testTelegram();
      setDeliveryNotice(result.message);
    } catch (caught) {
      setError(getErrorMessage(caught));
    } finally {
      setTesting(false);
    }
  }

  return (
    <>
      <PageHeader
        eyebrow="Kênh nhận nhắc thuốc"
        title="Kết nối thông báo"
        description={isOwner ? "Lời nhắc thuốc và cảnh báo té ngã qua Telegram chỉ gửi cho chủ nhóm." : "Xem lịch và xác nhận công việc trên web theo phân công của chủ nhóm."}
      />

      {!isOwner ? (
        <div className="info-box"><ShieldCheck size={18} aria-hidden="true" /><p>Bạn vẫn xem lịch và xác nhận trên web theo phân công. Người chăm sóc không cần liên kết Telegram.</p></div>
      ) : <>
      {error ? <ErrorNotice message={error} /> : null}
      {user?.telegram_delivery_configured === false ? (
        <ErrorNotice message="Máy chủ chưa bật gửi Telegram. Lịch thuốc vẫn hiển thị trên web; thông báo Telegram chỉ được gửi sau khi cấu hình bot và chạy tiến trình nhắc thuốc." />
      ) : user?.telegram_link_configured === false && !user?.telegram_linked ? (
        <ErrorNotice message="Máy chủ chưa cấu hình đủ thông tin để liên kết Telegram. Hãy hoàn tất cấu hình bot trước khi tạo liên kết." />
      ) : null}
      {user?.telegram_linked ? (
        <SuccessNotice message="Đã lưu liên kết Telegram cho tài khoản đang đăng nhập. Chọn Gửi tin kiểm tra để xác minh bot gửi được tin." />
      ) : null}
      {deliveryNotice ? <SuccessNotice message={deliveryNotice} /> : null}

      <section className="notification-connect-card">
        <span className="notification-connect-card__icon"><Send size={27} aria-hidden="true" /></span>
        <div className="notification-connect-card__content">
          <h2>Telegram Bot</h2>
          <p>
            Chủ nhóm chỉ cần liên kết một lần với bot HealthGuard để nhận lời nhắc thuốc và cảnh báo té ngã của nhóm.
            Hệ thống gửi đến cuộc trò chuyện đã liên kết, không dùng số điện thoại trong hồ sơ.
            Mã chỉ dùng một lần và hết hạn sau 15 phút.
          </p>
          <div className="info-box">
            <ShieldCheck size={18} aria-hidden="true" />
            <p>Chỉ liên kết Telegram của bạn. Không gửi đường dẫn liên kết cho người khác.</p>
          </div>

          <div className="notification-connect-card__actions">
              <Button type="button" onClick={createLink} loading={creating} disabled={checking || testing || user?.telegram_link_configured === false}>
                <BellRing size={18} aria-hidden="true" /> {user?.telegram_linked ? "Liên kết lại / đổi Telegram" : "Tạo liên kết Telegram"}
              </Button>
            <Button type="button" variant="secondary" onClick={checkConnection} loading={checking} disabled={creating || testing}>
              <RefreshCw size={17} aria-hidden="true" /> Kiểm tra lại trạng thái
            </Button>
            <Button type="button" variant="secondary" onClick={testDelivery} loading={testing} disabled={creating || checking || !user?.telegram_linked || user?.telegram_delivery_configured === false}>
              <Send size={17} aria-hidden="true" /> Gửi tin kiểm tra
            </Button>
          </div>

          {link ? (
            <div className="telegram-link-result" role="status">
              <div>
                <strong>Liên kết đã sẵn sàng</strong>
                <span>Hết hạn lúc {new Intl.DateTimeFormat("vi-VN", { dateStyle: "short", timeStyle: "short", timeZone: "Asia/Ho_Chi_Minh" }).format(new Date(link.expires_at))}</span>
                <TextareaField
                  label="Lệnh liên kết dự phòng"
                  readOnly
                  rows={2}
                  value={`/start ${new URL(link.deep_link).searchParams.get("start") ?? ""}`}
                  onFocus={(event) => event.currentTarget.select()}
                  hint="Gửi nguyên lệnh có mã. Nếu bot báo Telegram đang gắn với tài khoản khác, chỉ bấm Chuyển liên kết khi chính bạn vừa yêu cầu. Sau đó kiểm tra lại trạng thái trên web."
                />
              </div>
              <a className="button button--primary" href={link.deep_link} target="_blank" rel="noreferrer">
                Mở Telegram để liên kết <ExternalLink size={17} aria-hidden="true" />
              </a>
            </div>
          ) : null}
        </div>
      </section>
      </>}
    </>
  );
}
