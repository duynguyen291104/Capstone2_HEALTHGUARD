"use client";

import { BellRing, ExternalLink, RefreshCw, Send, ShieldCheck } from "lucide-react";
import { useEffect, useState } from "react";
import { useAuth } from "@/components/auth-provider";
import { Button, ErrorNotice, PageHeader, SuccessNotice } from "@/components/ui";
import { authApi, eldersApi, fallguardApi, getErrorMessage } from "@/lib/api";
import type { Elder, TelegramLink } from "@/lib/types";

export function NotificationsPage() {
  const { user } = useAuth();
  return <NotificationsWorkspace key={`${user?.id}:${user?.current_group?.care_group_id}:${user?.current_group?.role}`} />;
}

function NotificationsWorkspace() {
  const { user, refresh } = useAuth();
  const [link, setLink] = useState<TelegramLink | null>(null);
  const [error, setError] = useState("");
  const [creating, setCreating] = useState(false);
  const [checking, setChecking] = useState(false);
  const [elders, setElders] = useState<Elder[]>([]);
  const [elderId, setElderId] = useState("");
  const [aiLink, setAiLink] = useState("");
  const [openingAi, setOpeningAi] = useState(false);
  const groupId = user?.current_group?.care_group_id;
  const isOwner = user?.current_group?.role === "OWNER";

  useEffect(() => {
    let active = true;
    if (isOwner && groupId) {
      eldersApi.list().then((items) => { if (active) setElders(items.filter((item) => item.is_active)); })
        .catch((caught) => { if (active) setError(getErrorMessage(caught)); });
    }
    return () => { active = false; };
  }, [groupId, isOwner]);

  async function createAiLink() {
    if (!elderId || openingAi) return;
    setOpeningAi(true); setAiLink(""); setError("");
    try { setAiLink((await fallguardApi.createLink(elderId)).url); }
    catch (caught) { setError(getErrorMessage(caught)); }
    finally { setOpeningAi(false); }
  }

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
        eyebrow="Nhắc thuốc và cảnh báo té ngã"
        title="Kết nối thông báo"
        description="Chủ nhóm liên kết Telegram một lần để nhận cả nhắc thuốc và cảnh báo té ngã trên cùng một bot."
      />

      {error ? <ErrorNotice message={error} /> : null}
      {user?.telegram_linked ? (
        <SuccessNotice message="Tài khoản này đã được liên kết với Telegram." />
      ) : null}

      <section className="notification-connect-card">
        <span className="notification-connect-card__icon"><Send size={27} aria-hidden="true" /></span>
        <div className="notification-connect-card__content">
          <h2>Telegram Bot</h2>
          <p>
            HealthGuard gửi lời nhắc thuốc và cảnh báo AI về Telegram đã liên kết của chủ nhóm.
            Mã liên kết chỉ dùng một lần và hết hạn sau 15 phút.
          </p>
          <div className="info-box">
            <ShieldCheck size={18} aria-hidden="true" />
            <p>Chỉ liên kết Telegram của bạn. Không gửi đường dẫn liên kết cho người khác.</p>
          </div>

          <div className="notification-connect-card__actions">
            {!user?.telegram_linked ? (
              <Button type="button" onClick={createLink} loading={creating} disabled={checking}>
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
              </div>
              <a className="button button--primary" href={link.deep_link} target="_blank" rel="noreferrer">
                Mở Telegram <ExternalLink size={17} aria-hidden="true" />
              </a>
            </div>
          ) : null}
        </div>
      </section>
      {isOwner ? (
        <section className="notification-connect-card">
          <div className="notification-connect-card__content">
            <h2>Mở AI theo hồ sơ chăm sóc</h2>
            <p>Chọn đúng người được theo dõi. Cảnh báo camera và video của phiên này sẽ gửi về chủ nhóm của hồ sơ đã chọn.</p>
            <label htmlFor="fallguard-elder">Người được chăm sóc</label>
            <select id="fallguard-elder" value={elderId} onChange={(event) => { setElderId(event.target.value); setAiLink(""); }} disabled={openingAi}>
              <option value="">Chọn hồ sơ</option>
              {elders.map((elder) => <option key={elder.id} value={elder.id}>{elder.full_name}</option>)}
            </select>
            <div className="notification-connect-card__actions">
              <Button type="button" onClick={createAiLink} loading={openingAi} disabled={!elderId}>Tạo liên kết AI</Button>
              {aiLink ? <a className="button button--primary" href={aiLink} target="_blank" rel="noreferrer">Mở FallGuard AI <ExternalLink size={17} aria-hidden="true" /></a> : null}
            </div>
            <p>Liên kết AI dành riêng cho hồ sơ này. Không chia sẻ liên kết. {user?.telegram_linked ? "Telegram đã liên kết." : "Hãy liên kết Telegram trước để nhận thông báo."}</p>
          </div>
        </section>
      ) : null}
    </>
  );
}
