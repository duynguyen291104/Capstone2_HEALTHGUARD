"use client";

import { Film, History, RefreshCw, Send } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import { useAuth } from "@/components/auth-provider";
import { FallCameraTile } from "@/components/fall-camera-tile";
import { Button, EmptyState, ErrorNotice, Field, PageHeader, SelectField, SkeletonList } from "@/components/ui";
import { API_URL, eldersApi, fallApi, getErrorMessage, type FallEvent, type FallVideoProfile, type FallVideoResult } from "@/lib/api";
import { CAMERA_ROOMS } from "@/lib/camera-config";
import type { Elder } from "@/lib/types";

const deliveryLabels: Record<string, string> = {
  suppressed: "Đã tắt gửi cho lần này", pending: "Đang xử lý", disabled: "Bot Telegram chưa được cấu hình",
  no_recipients: "Chủ nhóm chưa liên kết Telegram", failed: "Gửi thất bại", partial: "Gửi được một phần", sent: "Đã gửi qua bot",
};
const suffixes = [".mp4", ".avi", ".mov", ".mkv", ".webm", ".m4v"];
const videoOutcomeLabels = {
  confirmed: "AI xác nhận té ngã",
  suspected: "Có dấu hiệu té ngã, cần xem lại",
  insufficient: "Chưa đủ hình ảnh tư thế để kết luận",
  no_signal: "AI chưa phát hiện dấu hiệu té ngã trong phần quan sát được",
};

function VideoPanel({ elderId, ready, notify, onBusy, onEvent }: {
  elderId: string; ready: boolean; notify: boolean; onBusy: (busy: boolean) => void; onEvent: () => void;
}) {
  const [file, setFile] = useState<File | null>(null);
  const [profile, setProfile] = useState<FallVideoProfile>("auto");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const [result, setResult] = useState<FallVideoResult | null>(null);
  const alive = useRef(false);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);

  async function analyze(event: React.FormEvent) {
    event.preventDefault();
    if (!ready || !file || pending) return;
    const suffix = file.name.match(/\.[a-z0-9]+$/i)?.[0].toLowerCase() ?? "";
    if (!suffixes.includes(suffix) || !file.size || file.size > 50 * 1024 * 1024) return setError("Hãy chọn video đúng định dạng, có dữ liệu và tối đa 50 MB.");
    setPending(true); onBusy(true); setResult(null); setError("");
    try {
      const data = await fallApi.video(elderId, file, suffix, profile, notify);
      if (alive.current) { setResult(data); onEvent(); }
    } catch (caught) { if (alive.current) setError(getErrorMessage(caught)); }
    finally { if (alive.current) { setPending(false); onBusy(false); } }
  }

  return <section className="fall-card">
    <div className="fall-card__heading"><span className="feature-icon feature-icon--blue"><Film size={22} /></span><div><h2>Phân tích video AI</h2><p>Tải video tối đa 50 MB và 120 giây để phân tích.</p></div></div>
    {error && <ErrorNotice message={error} />}
    <form className="form-stack" onSubmit={analyze}>
      <Field label="Chọn video" type="file" accept={suffixes.join(",")} required disabled={pending} onChange={event => {
        const selected = event.target.files?.[0] ?? null;
        setFile(selected);
        setProfile("auto");
        setResult(null); setError("");
      }} />
      <SelectField label="Bố cục video" value={profile} disabled={pending} onChange={event => { setProfile(event.target.value as FallVideoProfile); setResult(null); }}>
        <option value="auto">Tự nhận diện (mặc định)</option>
        <option value="normal">Video thường · dùng toàn khung hình</option>
        <option value="urfd">Mẫu URFD · ảnh độ sâu bên trái, ảnh màu bên phải</option>
      </SelectField>
      <p className="fall-note">Với mẫu URFD, AI phân tích nửa ảnh màu. Tin Telegram cho loại clip này có nhãn “VIDEO MẪU”.</p>
      <Button type="submit" loading={pending} disabled={!ready || pending || !file}>Phân tích video</Button>
    </form>
    <p className="fall-note">Nếu đang mở camera ở cửa sổ khác, hãy tắt camera trước khi phân tích video.</p>
    {result && <div className="fall-result" role="status">
      <h3>{videoOutcomeLabels[result.outcome] ?? (result.event_ids.length ? videoOutcomeLabels.confirmed : "Cần khởi động lại dịch vụ AI để xem kết quả chi tiết")}</h3>
      {result.profile && <p>{result.profile === "urfd" ? "Đã phân tích nửa ảnh màu của mẫu URFD." : "Đã phân tích toàn khung hình."}</p>}
      {result.signal_ms != null && <p>{result.outcome === "confirmed" ? "AI xác nhận" : "AI ghi nhận dấu hiệu"} ở giây {(result.signal_ms / 1000).toLocaleString("vi-VN", { maximumFractionDigits: 2 })} của video.</p>}
      {result.outcome === "suspected" && <p>Hãy xem lại chuyển động ở thời điểm trên để kiểm tra.</p>}
      {Boolean(result.deliveries?.length) && <p>Telegram · {[...new Set(result.deliveries)].map(status => deliveryLabels[status] ?? status).join(", ")}</p>}
      {result.outcome === "insufficient" && <p>Hãy chọn đoạn thấy rõ người trước, trong và sau chuyển động.</p>}
      <p>Đọc {result.frames} khung hình. Nhận được tư thế ở {result.pose_frames}{result.sampled_frames != null ? `/${result.sampled_frames}` : ""} khung đã lấy mẫu.</p>
      {result.bounded && <p>AI chỉ xử lý một phần clip do giới hạn thời lượng.</p>}
      {result.video_path && <><video controls playsInline preload="metadata" crossOrigin="use-credentials" src={API_URL + result.video_path} aria-label="Video kết quả FallGuard" /><a className="text-link" href={API_URL + result.video_path} target="_blank" rel="noreferrer">Mở video kết quả</a></>}
      <p className="fall-note">Video kết quả tạm thời. Nếu trình duyệt không phát được, mở riêng để tải và xem bằng trình phát hỗ trợ.</p>
    </div>}
  </section>;
}

function FallWorkspace({ elder, mode, locked, onBusy }: { elder: Elder; mode: "camera" | "video"; locked: boolean; onBusy: (busy: boolean) => void }) {
  const { user } = useAuth();
  const [ready, setReady] = useState<boolean | null>(null);
  const [checking, setChecking] = useState(false);
  const [error, setError] = useState("");
  const [deviceCode, setDeviceCode] = useState("");
  const [notify, setNotify] = useState(true);
  const [cameraBusy, setCameraBusy] = useState<Record<number, boolean>>({});
  const [history, setHistory] = useState<FallEvent[]>([]);
  const [historyError, setHistoryError] = useState("");
  const alive = useRef(false);
  const historyRequest = useRef(0);
  const id = elder.id;

  const refreshHistory = useCallback(async () => {
    const version = ++historyRequest.current;
    try {
      const data = await fallApi.history(id);
      if (alive.current && version === historyRequest.current) { setHistory(data); setHistoryError(""); }
    } catch (caught) { if (alive.current && version === historyRequest.current) setHistoryError(getErrorMessage(caught)); }
  }, [id]);

  useEffect(() => {
    alive.current = true;
    fallApi.health(id).then(
      value => { if (alive.current) setReady(value.ready); },
      caught => { if (alive.current) { setReady(false); setError(getErrorMessage(caught)); } },
    );
    const timer = window.setTimeout(() => { void refreshHistory(); }, 0);
    return () => { alive.current = false; historyRequest.current += 1; window.clearTimeout(timer); };
  }, [id, refreshHistory]);

  const updateCameraBusy = useCallback((slot: number, busy: boolean) => {
    setCameraBusy(current => ({ ...current, [slot]: busy }));
  }, []);
  const anyCameraBusy = Object.values(cameraBusy).some(Boolean);
  useEffect(() => {
    if (!anyCameraBusy) return;
    const timer = window.setInterval(refreshHistory, 8000);
    return () => window.clearInterval(timer);
  }, [anyCameraBusy, refreshHistory]);
  useEffect(() => { if (mode === "camera") onBusy(anyCameraBusy); }, [anyCameraBusy, mode, onBusy]);

  async function check() {
    if (checking) return;
    setChecking(true); setError("");
    try { setReady((await fallApi.health(id)).ready); }
    catch (caught) { setReady(false); setError(getErrorMessage(caught)); }
    finally { setChecking(false); }
  }

  return <>
    <div className="fall-status" id="fallguard-status"><span role="status">{ready === null ? "Đang kiểm tra AI…" : ready ? "Dịch vụ FallGuard đã sẵn sàng" : "Dịch vụ FallGuard chưa sẵn sàng"}</span><Button type="button" variant="secondary" loading={checking} onClick={check}><RefreshCw size={16} /> Kiểm tra lại</Button></div>
    {ready === false && <p className="fall-note">Chạy <code>.\run-healthguard.cmd --telegram-polling --with-ai</code> để bật AI cùng Telegram.</p>}
    {error && <ErrorNotice message={error} />}
    <div className="info-strip"><Send size={18} /><div><label><input type="checkbox" checked={notify} disabled={locked || anyCameraBusy} onChange={event => setNotify(event.target.checked)} /> {mode === "video" ? "Gửi Telegram khi video có dấu hiệu ngã hoặc AI xác nhận ngã" : "Gửi Telegram khi AI xác nhận ngã trên camera"}</label><p>Người nhận là chủ nhóm đã liên kết Telegram. {user?.current_group?.role === "OWNER" && <Link className="text-link" href="/thong-bao">Quản lý liên kết Telegram</Link>}</p></div></div>
    {mode === "camera" ? <>
      <div className="toolbar-card camera-setup"><Field id="camera-code" label="Mã bật camera trên PowerShell" type="password" autoComplete="off" maxLength={64} value={deviceCode} disabled={anyCameraBusy} onChange={event => setDeviceCode(event.target.value)} hint="Chép mã ở dòng “Mã bật camera” trong cửa sổ đang chạy HealthGuard. Dùng chung mã này cho cả 4 khung." /><p>Mở DroidCam trên từng điện thoại, nhập Wi-Fi IP và Port tương ứng vào từng khung. Giữ trang này mở khi theo dõi.</p></div>
      <div className="camera-wall">{CAMERA_ROOMS.map((_, slot) => <FallCameraTile key={slot} slot={slot} elderId={id} storageScope={`${user?.id}:${user?.current_group?.care_group_id}`} ready={ready} deviceCode={deviceCode} notify={notify} onBusy={updateCameraBusy} onEvent={refreshHistory} />)}</div>
      <p className="fall-note">Mỗi khung cần một nguồn camera riêng. Cấu hình IP và khu vực được lưu trên trình duyệt này. Khi rời trang hoặc mất kết nối, camera sẽ dừng.</p>
    </> : <VideoPanel elderId={id} ready={ready === true} notify={notify} onBusy={onBusy} onEvent={refreshHistory} />}
    <section className="fall-card fall-dashboard">
      <div className="fall-card__heading"><span className="feature-icon feature-icon--peach"><History size={22} /></span><div><h2>Lịch sử AI ghi nhận té ngã</h2><p>Các sự kiện của hồ sơ đang chọn.</p></div></div>
      <Button type="button" variant="secondary" onClick={() => void refreshHistory()}><RefreshCw size={16} /> Làm mới lịch sử</Button>
      {historyError && <ErrorNotice message={historyError} />}
      {!historyError && (history.length ? <ul className="fall-history">{history.map(item => {
        const snapshot = `${API_URL}/elders/${id}/fallguard/events/${encodeURIComponent(item.id)}/snapshot`;
        return <li key={item.id}>
          {item.has_snapshot && <a href={snapshot} target="_blank" rel="noreferrer" aria-label="Mở ảnh sự kiện">
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img src={snapshot} crossOrigin="use-credentials" loading="lazy" alt="Ảnh tại thời điểm AI ghi nhận" />
          </a>}
          <div className="fall-history__details">
            <strong>{item.outcome === "suspected" ? "Nghi ngờ té ngã" : "AI xác nhận té ngã"} · {item.source === "camera" ? item.camera_name ?? "Camera trực tiếp" : "Video tải lên"}</strong>
            <time dateTime={item.created_at}>Ghi nhận lúc {new Date(item.created_at).toLocaleString("vi-VN", { timeZone: "Asia/Ho_Chi_Minh" })}</time>
            {item.clip_ms != null && <span>Vị trí trong video · {(item.clip_ms / 1000).toLocaleString("vi-VN")} giây</span>}
            <span>Telegram · {deliveryLabels[item.telegram_status] ?? item.telegram_status}</span>
          </div>
        </li>;
      })}</ul> : <p className="fall-note">Chưa có sự kiện nào cho hồ sơ này.</p>)}
    </section>
  </>;
}

function FallPage({ mode }: { mode: "camera" | "video" }) {
  const [elders, setElders] = useState<Elder[]>([]);
  const [id, setId] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [locked, setLocked] = useState(false);
  useEffect(() => {
    let active = true;
    eldersApi.list().then(items => {
      if (!active) return;
      const available = items.filter(elder => elder.is_active);
      setElders(available); setId(available[0]?.id ?? "");
    }).catch(caught => { if (active) setError(getErrorMessage(caught)); }).finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, []);
  const elder = elders.find(item => item.id === id);
  return <>
    <PageHeader title={mode === "camera" ? "Phát hiện té ngã" : "Phân tích video AI"} description={mode === "camera" ? "Theo dõi đồng thời tối đa 4 camera theo từng khu vực." : "Phân tích video đã ghi và xem kết quả theo hồ sơ chăm sóc."} />
    {error && <ErrorNotice message={error} />}
    {loading ? <SkeletonList /> : <>
      <div className="toolbar-card"><label className="field"><span className="field__label">Người được theo dõi</span><select className="field__control" disabled={locked || !elders.length} value={id} onChange={event => setId(event.target.value)}>{!elders.length && <option value="">Chưa có hồ sơ khả dụng</option>}{elders.map(item => <option key={item.id} value={item.id}>{item.full_name}</option>)}</select></label><p>{mode === "camera" ? "Cả 4 camera ghi sự kiện vào hồ sơ đang chọn. Tắt các camera trước khi đổi hồ sơ." : "Chọn đúng hồ sơ trước khi phân tích video."}</p></div>
      {elder ? <FallWorkspace key={`${mode}:${elder.id}`} elder={elder} mode={mode} locked={locked} onBusy={setLocked} /> : !error && <EmptyState title="Chưa có hồ sơ để theo dõi" description="Hãy thêm hồ sơ hoặc nhờ chủ nhóm phân công hồ sơ chăm sóc." />}
    </>}
    <p className="fall-note">FallGuard có thể bỏ sót hoặc báo nhầm. Kết quả dùng để hỗ trợ kiểm tra trực tiếp, không thay thế chăm sóc hay cấp cứu.</p>
  </>;
}

export function FallDetectionPage() { return <FallPage mode="camera" />; }
export function FallVideoPage() { return <FallPage mode="video" />; }
