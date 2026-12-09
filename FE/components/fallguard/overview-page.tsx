"use client";
/* eslint-disable @next/next/no-img-element -- MJPEG streams cannot use next/image. */

import { Activity, Camera, CheckCircle2, CircleAlert, Play, RefreshCw, Square, Upload } from "lucide-react";
import { useRouter } from "next/navigation";
import { FormEvent, useCallback, useEffect, useMemo, useState } from "react";
import { Button, ErrorNotice, PageHeader } from "@/components/ui";
import {
  FALLGUARD_API,
  type EventList,
  type FallGuardEvent,
  type FallGuardHealth,
  type FallGuardMetrics,
  type LiveSources,
  type LiveStatus,
  fallguardMedia,
  fallguardRequest,
  formatDuration,
  formatEventTime,
} from "@/lib/fallguard";

type DashboardData = {
  health: FallGuardHealth;
  metrics: FallGuardMetrics;
  events: EventList;
  sources: LiveSources;
  live: LiveStatus;
};

const initialSource: LiveSources = { cameras: [0], videos: [], allow_network_sources: false };

function riskClass(level: unknown) {
  return `fallguard-risk fallguard-risk--${String(level ?? "low").toLowerCase()}`;
}

function numberFrom(value: unknown, fallback = 0) {
  return typeof value === "number" && Number.isFinite(value) ? value : fallback;
}

export function FallGuardOverviewPage() {
  const router = useRouter();
  const [data, setData] = useState<DashboardData | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [source, setSource] = useState("0");
  const [cameraId, setCameraId] = useState("CAM-LIVE-01");
  const [loop, setLoop] = useState(false);
  const [urfdPreview, setUrfdPreview] = useState(false);
  const [uploadFile, setUploadFile] = useState<File | null>(null);
  const [uploadResult, setUploadResult] = useState<Record<string, unknown> | null>(null);

  const fetchDashboard = useCallback(async () => {
    const [health, metrics, events, sources, live] = await Promise.all([
      fallguardRequest<FallGuardHealth>("/health"),
      fallguardRequest<FallGuardMetrics>("/v1/metrics/summary"),
      fallguardRequest<EventList>("/v1/events?limit=20"),
      fallguardRequest<LiveSources>("/v1/live/sources"),
      fallguardRequest<LiveStatus>("/v1/live/status"),
    ]);
    return { health, metrics, events, sources, live } satisfies DashboardData;
  }, []);

  const refresh = useCallback(async () => {
    try {
      setData(await fetchDashboard());
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Không kết nối được FallGuard AI");
    }
  }, [fetchDashboard]);

  useEffect(() => {
    let active = true;
    const poll = () => {
      void fetchDashboard().then(
        (next) => { if (active) setData(next); },
        (caught: unknown) => { if (active) setError(caught instanceof Error ? caught.message : "Không kết nối được FallGuard AI"); },
      );
    };
    poll();
    const timer = window.setInterval(poll, 3000);
    return () => { active = false; window.clearInterval(timer); };
  }, [fetchDashboard]);

  const sources = data?.sources ?? initialSource;
  const running = Boolean(data?.live.session.running);
  const latest = data?.live.latest ?? null;
  const latestEvent = (data?.live.alerts?.at(-1) ?? data?.events.items.at(0)) as FallGuardEvent | undefined;
  const sourceOptions = useMemo(() => [
    ...sources.cameras.map((item) => ({ value: String(item), label: `Webcam ${item}` })),
    ...sources.videos.map((item) => ({ value: item.path, label: item.name })),
  ], [sources]);

  async function changeLive(action: "start" | "stop") {
    setBusy(true);
    setError("");
    try {
      if (action === "start") {
        await fallguardRequest("/v1/live/start", {
          method: "POST",
          body: JSON.stringify({
            source,
            camera_id: cameraId,
            urfd_preview: urfdPreview,
            loop,
            realtime: true,
          }),
        });
      } else {
        await fallguardRequest("/v1/live/stop", { method: "POST", body: "{}" });
      }
      await refresh();
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Không thay đổi được phiên giám sát");
    } finally {
      setBusy(false);
    }
  }

  async function acknowledge(eventId: string, resolution: "acknowledged" | "false_alarm") {
    setBusy(true);
    try {
      await fallguardRequest(`/v1/events/${encodeURIComponent(eventId)}/acknowledge`, {
        method: "POST",
        body: JSON.stringify({ resolution, by: "HealthGuard" }),
      });
      await refresh();
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Không xác nhận được sự kiện");
    } finally {
      setBusy(false);
    }
  }

  async function startCall(eventId: string) {
    setBusy(true);
    try {
      const result = await fallguardRequest<{ call: { call_id: string }; join_token: string }>("/v1/calls", {
        method: "POST",
        body: JSON.stringify({ event_id: eventId }),
      });
      router.push(`/giam-sat/thiet-bi-tai-nha?call=${encodeURIComponent(result.call.call_id)}#t=${encodeURIComponent(result.join_token)}`);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Không bắt đầu được cuộc gọi");
      setBusy(false);
    }
  }

  async function uploadVideo(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!uploadFile) return;
    setBusy(true);
    setError("");
    try {
      const form = new FormData();
      form.set("file", uploadFile);
      const query = new URLSearchParams({ camera_id: cameraId, urfd_preview: String(urfdPreview) });
      const result = await fallguardRequest<Record<string, unknown>>(`/v1/predict/video?${query}`, {
        method: "POST",
        body: form,
      });
      setUploadResult(result);
      await refresh();
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Không phân tích được video");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="fallguard-native">
      <PageHeader
        title="Giám sát té ngã"
        description="Theo dõi trực tiếp, xác minh cảnh báo và phân tích video ngay trong HealthGuard."
        action={<Button variant="secondary" onClick={() => void refresh()}><RefreshCw size={17} /> Làm mới</Button>}
      />

      {error ? <ErrorNotice message={error} /> : null}

      <section className="fallguard-kpis" aria-label="Chỉ số giám sát">
        {[
          ["Tổng sự kiện", data?.metrics.total_events ?? "—", "Lịch sử đã ghi nhận"],
          ["Nguy cơ cao", data?.metrics.high_risk ?? "—", "Cần được chú ý"],
          ["Tự phục hồi", data?.metrics.recovered ?? "—", "Đã đứng dậy an toàn"],
          ["Bất động trung bình", data ? formatDuration(data.metrics.average_inactive_seconds) : "—", "Sau sự kiện"],
        ].map(([label, value, hint]) => (
          <article className="fallguard-card fallguard-kpi" key={label}>
            <small>{label}</small><strong>{value}</strong><span>{hint}</span>
          </article>
        ))}
      </section>

      <section className="fallguard-card fallguard-section">
        <div className="fallguard-section__heading">
          <div><h2>Giám sát thời gian thực</h2><p>Chạy webcam hoặc video mẫu bằng model FallGuard hiện tại.</p></div>
          <span className={running ? "status-dot status-dot--active" : "status-dot"}>{running ? "Đang giám sát" : "Đang nghỉ"}</span>
        </div>

        {latestEvent && String(latestEvent.state).includes("FALL") ? (
          <div className="fallguard-alert" role="alert">
            <CircleAlert size={22} />
            <div><strong>Phát hiện sự kiện cần kiểm tra</strong><span>{latestEvent.event_id} · {latestEvent.camera_id ?? "Không rõ camera"}</span></div>
            <div className="fallguard-actions">
              <Button disabled={busy} onClick={() => void acknowledge(latestEvent.event_id, "acknowledged")}>Đã kiểm tra</Button>
              <Button variant="secondary" disabled={busy} onClick={() => void acknowledge(latestEvent.event_id, "false_alarm")}>Cảnh báo giả</Button>
              <Button variant="secondary" disabled={busy} onClick={() => void startCall(latestEvent.event_id)}>Gọi video</Button>
            </div>
          </div>
        ) : null}

        <div className="fallguard-live-grid">
          <div>
            <div className="fallguard-video">
              {running ? <img src={`${FALLGUARD_API}/v1/live/stream.mjpg`} alt="Luồng giám sát trực tiếp" /> : (
                <div><Camera size={34} /><strong>Chưa có phiên giám sát</strong><p>Chọn nguồn rồi nhấn “Bắt đầu”.</p></div>
              )}
            </div>
            <div className="fallguard-controls">
              <label><span>Nguồn</span><select value={source} onChange={(event) => setSource(event.target.value)}>{sourceOptions.map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}</select></label>
              <label><span>Camera ID</span><input value={cameraId} maxLength={128} onChange={(event) => setCameraId(event.target.value)} /></label>
              <label className="fallguard-check"><input type="checkbox" checked={urfdPreview} onChange={(event) => setUrfdPreview(event.target.checked)} /> Video URFD</label>
              <label className="fallguard-check"><input type="checkbox" checked={loop} onChange={(event) => setLoop(event.target.checked)} /> Lặp lại</label>
              <Button disabled={busy || running} onClick={() => void changeLive("start")}><Play size={16} /> Bắt đầu</Button>
              <Button variant="secondary" disabled={busy || !running} onClick={() => void changeLive("stop")}><Square size={15} /> Dừng</Button>
            </div>
          </div>
          <aside className="fallguard-live-stats">
            <article><small>Điểm rủi ro</small><strong>{numberFrom(latest?.risk_score)}</strong><span className={riskClass(latest?.risk_level)}>{String(latest?.risk_level ?? "THẤP")}</span></article>
            <div className="fallguard-stat-grid">
              <div><small>Xác suất ngã</small><strong>{latest?.fall_probability == null ? "—" : `${Math.round(numberFrom(latest.fall_probability) * 100)}%`}</strong></div>
              <div><small>Tư thế</small><strong>{String(latest?.posture ?? latest?.activity ?? "—")}</strong></div>
              <div><small>Bất động</small><strong>{formatDuration(numberFrom(latest?.inactive_seconds))}</strong></div>
              <div><small>Khung xử lý</small><strong>{numberFrom(latest?.frame_index ?? latest?.frames_processed)}</strong></div>
            </div>
          </aside>
        </div>
      </section>

      <div className="fallguard-two-columns">
        <section className="fallguard-card fallguard-section">
          <div className="fallguard-section__heading"><div><h2>Phân tích video</h2><p>Tải video lên để chạy toàn bộ pipeline AI.</p></div><Upload size={20} /></div>
          <form className="fallguard-upload" onSubmit={uploadVideo}>
            <label className="fallguard-dropzone"><input type="file" accept="video/*" onChange={(event) => setUploadFile(event.target.files?.[0] ?? null)} /><Upload size={28} /><strong>{uploadFile?.name ?? "Chọn video cần phân tích"}</strong><span>MP4, MOV, AVI, MKV hoặc WEBM</span></label>
            <Button type="submit" loading={busy} disabled={!uploadFile}>Phân tích video</Button>
          </form>
        </section>
        <section className="fallguard-card fallguard-section">
          <div className="fallguard-section__heading"><div><h2>Kết quả gần nhất</h2><p>Kết quả xác suất và trạng thái sau xử lý.</p></div><Activity size={20} /></div>
          {uploadResult ? (
            <div className="fallguard-result">
              <strong>{String(uploadResult.final_state ?? uploadResult.state ?? "Đã phân tích")}</strong>
              <p>{Array.isArray(uploadResult.events) ? `${uploadResult.events.length} sự kiện được ghi nhận` : "Pipeline đã hoàn tất."}</p>
              {typeof uploadResult.output_video_url === "string" ? <a className="button button--secondary" href={fallguardMedia(uploadResult.output_video_url)} target="_blank">Xem video chú thích</a> : null}
            </div>
          ) : <div className="fallguard-empty"><CheckCircle2 size={30} /><strong>Chưa có video được phân tích</strong><p>Kết quả mới sẽ xuất hiện tại đây.</p></div>}
        </section>
      </div>

      <section className="fallguard-card fallguard-section">
        <div className="fallguard-section__heading"><div><h2>Lịch sử sự kiện</h2><p>{data?.events.total ?? 0} sự kiện trong database FallGuard.</p></div></div>
        <div className="table-wrap">
          <table className="fallguard-table">
            <thead><tr><th>Thời điểm</th><th>Sự kiện / Camera</th><th>Trạng thái</th><th>Nguy cơ</th><th>Bất động</th><th>Thao tác</th></tr></thead>
            <tbody>
              {data?.events.items.length ? data.events.items.map((item) => (
                <tr key={item.event_id}>
                  <td>{formatEventTime(item.created_at)}</td>
                  <td><strong>{item.event_id}</strong><small>{item.camera_id ?? "—"}</small></td>
                  <td>{item.state ?? "—"}</td>
                  <td><span className={riskClass(item.risk_level)}>{item.risk_level ?? "—"}</span></td>
                  <td>{formatDuration(item.inactive_seconds)}</td>
                  <td><div className="fallguard-table-actions"><button onClick={() => void acknowledge(item.event_id, "acknowledged")}>Xác nhận</button><button onClick={() => void startCall(item.event_id)}>Gọi</button></div></td>
                </tr>
              )) : <tr><td colSpan={6} className="fallguard-table-empty">Chưa có sự kiện nào.</td></tr>}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
