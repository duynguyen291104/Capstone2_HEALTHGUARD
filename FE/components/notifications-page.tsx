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

  async function createLink() {
    if (creating || checking) return;
    setCreating(true);
    setLink(null);
    setError("");
    try {
      setLink(await authApi.createTelegramLink());
    } catch (caught) {
      setError(getErrorMessage(caught));
    } finally {
      setCreating(false);
    }
  }

  async function checkConnection() {
    if (checking || creating) return;
    setChecking(true);
    setError("");
    try {
      await refresh();
    } catch (caught) {
      setError(getErrorMessage(caught));
    } finally {
      setChecking(false);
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
        <SuccessNotice message="Tài khoản này đã được liên kết với Telegram." />
      ) : null}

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
            {!user?.telegram_linked ? (
              <Button type="button" onClick={createLink} loading={creating} disabled={checking || user?.telegram_link_configured === false}>
                <BellRing size={18} aria-hidden="true" /> Tạo liên kết Telegram
              </Button>
            ) : null}
            <Button type="button" variant="secondary" onClick={checkConnection} loading={checking} disabled={creating}>
              <RefreshCw size={17} aria-hidden="true" /> Kiểm tra lại trạng thái
            </Button>
          </div>

          {link && !user?.telegram_linked ? (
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
                  hint="Nếu bot chỉ nhận /start, hãy sao chép nguyên lệnh có mã ở trên và dán vào cuộc trò chuyện với bot trước khi hết hạn."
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
