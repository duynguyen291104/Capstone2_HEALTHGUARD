"use client";

import { Camera, Play, Square } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Button, ErrorNotice, Field, SelectField } from "@/components/ui";
import { fallApi, getErrorMessage } from "@/lib/api";
import { defaultCameraConfig, restoreCameraConfig, validateCameraConfig, type CameraConfig } from "@/lib/camera-config";

const labels: Record<string, string> = {
  WARMING_UP: "Đang thu đủ khung hình", NORMAL: "Đang theo dõi", POSSIBLE_FALL: "Nghi ngờ té ngã",
  VERIFYING: "Đang kiểm tra", CONFIRMED_FALL: "AI ghi nhận té ngã", RECOVERED: "Đã hồi phục tư thế",
};
const postures: Record<string, string> = { UPRIGHT: "Thẳng người", TRANSITION: "Đang chuyển tư thế", LYING: "Nằm" };

export function FallCameraTile({ elderId, slot, storageScope, ready, deviceCode, notify, onBusy, onEvent }: {
  elderId: string; slot: number; storageScope: string; ready: boolean | null; deviceCode: string; notify: boolean;
  onBusy: (slot: number, busy: boolean) => void; onEvent: () => void;
}) {
  const [config, setConfig] = useState(() => defaultCameraConfig(slot));
  const [loaded, setLoaded] = useState(false);
  const [session, setSession] = useState<string | null>(null);
  const [pending, setPending] = useState<"start" | "stop" | null>(null);
  const [preview, setPreview] = useState("");
  const [state, setState] = useState("WARMING_UP");
  const [reading, setReading] = useState("");
  const [error, setError] = useState("");
  const alive = useRef(false);
  const sessionRef = useRef<string | null>(null);
  const storageKey = `healthguard-camera:${storageScope}:${elderId}:${slot}`;
  const active = Boolean(session || pending);

  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
      const owned = sessionRef.current;
      if (owned) void fallApi.camera(elderId, owned, "stop").catch(() => {});
    };
  }, [elderId]);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      try { setConfig(restoreCameraConfig(window.localStorage.getItem(storageKey), slot)); }
      catch { /* Camera setup remains usable when browser storage is disabled. */ }
      setLoaded(true);
    }, 0);
    return () => window.clearTimeout(timer);
  }, [storageKey, slot]);

  useEffect(() => {
    if (!loaded) return;
    try { window.localStorage.setItem(storageKey, JSON.stringify(config)); }
    catch { /* Do not store session handles or the camera authorization code. */ }
  }, [config, loaded, storageKey]);

  useEffect(() => {
    if (!session) return;
    const owned = session;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    let eventTimer: ReturnType<typeof setTimeout>;
    let previousState = "";
    async function poll() {
      try {
        const data = await fallApi.camera(elderId, owned, "status", controller.signal);
        if (controller.signal.aborted) return;
        setPreview(data.jpeg ?? "");
        setState(data.state);
        setReading(data.posture && data.probability != null ? `${postures[data.posture] ?? data.posture} · Điểm ngã ${Math.round(data.probability * 100)}%` : "");
        if (data.status === "failed" || data.status === "stopped") {
          sessionRef.current = null; setSession(null); setPreview(""); onBusy(slot, false);
          if (data.error) setError(data.error);
          return;
        }
        if (data.state === "CONFIRMED_FALL" && previousState !== data.state) {
          clearTimeout(eventTimer);
          eventTimer = setTimeout(onEvent, 1500);
        }
        previousState = data.state;
        timer = setTimeout(poll, 500);
      } catch (caught) {
        if (controller.signal.aborted) return;
        setError(getErrorMessage(caught)); setPreview(""); setSession(null);
        sessionRef.current = null; onBusy(slot, false);
        void fallApi.camera(elderId, owned, "stop").catch(() => {});
      }
    }
    void poll();
    return () => { controller.abort(); clearTimeout(timer); clearTimeout(eventTimer); };
  }, [elderId, session, slot, onBusy, onEvent]);

  function update(key: keyof CameraConfig, value: string) {
    setConfig(current => ({ ...current, [key]: value }));
  }

  async function start() {
    if (active || !ready || !loaded) return;
    const validation = validateCameraConfig(config);
    if (validation) return setError(validation);
    if (deviceCode.trim().length < 8) return;
    setError(""); setReading(""); setState("WARMING_UP"); setPending("start"); onBusy(slot, true);
    try {
      const result = await fallApi.startCamera(elderId, {
        index: config.source === "device" ? Number(config.index) : 0,
        phone_ip: config.source === "droidcam" ? config.ip.trim() : null,
        phone_port: config.source === "droidcam" ? Number(config.port) : 4747,
        camera_name: config.name.trim(), notify, device_code: deviceCode.trim(),
      });
      if (!alive.current) { void fallApi.camera(elderId, result.session_id, "stop").catch(() => {}); return; }
      sessionRef.current = result.session_id; setSession(result.session_id);
    } catch (caught) {
      if (alive.current) { setError(getErrorMessage(caught)); onBusy(slot, false); }
    } finally { if (alive.current) setPending(null); }
  }

  async function stop() {
    const owned = sessionRef.current;
    if (!owned || pending) return;
    setPending("stop"); setSession(null); setPreview("");
    try { await fallApi.camera(elderId, owned, "stop"); }
    catch (caught) { if (alive.current) setError(`${getErrorMessage(caught)} Phiên sẽ tự hết hạn khi mất kết nối.`); }
    finally {
      sessionRef.current = null;
      if (alive.current) { setPending(null); onBusy(slot, false); onEvent(); }
    }
  }

  return <section className="fall-card camera-tile">
    <div className="camera-tile__heading"><div><Camera size={20} /><h2>{config.name || `Camera ${slot + 1}`}</h2></div><span className={preview ? "status-dot status-dot--active" : "status-dot"}>{preview ? "Đang nhận hình" : session || pending === "start" ? "Đang kết nối" : "Chưa kết nối"}</span></div>
    <div className={`fall-preview ${state === "CONFIRMED_FALL" && session ? "fall-preview--alert" : ""}`}>
      {preview
        // Authenticated camera frames are short-lived data URLs, never public URLs.
        // eslint-disable-next-line @next/next/no-img-element
        ? <img src={`data:image/jpeg;base64,${preview}`} alt={`Camera ${config.name} đang được FallGuard phân tích`} />
        : <div><Camera size={32} /><p>{pending === "start" || session ? "Đang mở camera AI…" : "Camera đang tắt"}</p></div>}
      {session && preview && <div className="camera-tile__state"><strong role="status">{labels[state] ?? state}</strong>{reading && <small>{reading}</small>}</div>}
    </div>
    {error && <ErrorNotice message={error} />}
    <details className="camera-tile__settings" open={!active}>
      <summary>Cấu hình nguồn camera</summary>
      <div className="form-stack">
        <Field label="Tên khu vực" value={config.name} maxLength={80} disabled={active || !loaded} onChange={event => update("name", event.target.value)} />
        <SelectField label="Nguồn hình" value={config.source} disabled={active || !loaded} onChange={event => update("source", event.target.value)}>
          <option value="droidcam">Điện thoại — DroidCam qua Wi-Fi</option><option value="device">Webcam / DroidCam đã kết nối trên PC</option>
        </SelectField>
        {config.source === "droidcam" ? <div className="camera-tile__inputs">
          <Field label="Wi-Fi IP trên điện thoại" value={config.ip} inputMode="decimal" placeholder={`192.168.1.${101 + slot}`} maxLength={15} disabled={active || !loaded} onChange={event => update("ip", event.target.value)} />
          <Field label="DroidCam Port" value={config.port} type="number" min={1} max={65535} disabled={active || !loaded} onChange={event => update("port", event.target.value)} />
        </div> : <Field label="Số camera trên PC (0–9)" value={config.index} type="number" min={0} max={9} step={1} disabled={active || !loaded} onChange={event => update("index", event.target.value)} />}
      </div>
      {!active && config.source === "droidcam" && !validateCameraConfig(config) && <p className="fall-note">
        <a className="text-link" href={`http://${config.ip.trim()}:${Number(config.port)}/video`} target="_blank" rel="noreferrer">Xem thử luồng DroidCam trên PC</a>. Đóng tab xem thử và dừng kết nối của điện thoại này trong DroidCam PC Client trước khi bật tại đây.
      </p>}
    </details>
    <div className="fall-actions">{session || pending === "stop"
      ? <Button type="button" variant="secondary" loading={pending === "stop"} onClick={stop}><Square size={16} /> Tắt camera</Button>
      : ready === false
        ? <a className="text-link" href="#fallguard-status">AI chưa sẵn sàng · Kiểm tra kết nối AI</a>
        : ready && loaded && deviceCode.trim().length < 8
          ? <a className="text-link" href="#camera-code">Nhập mã từ PowerShell để bật camera</a>
          : <Button type="button" loading={pending === "start"} disabled={!ready || !loaded} onClick={start}><Play size={16} /> {ready === null ? "Đang kiểm tra AI…" : "Bật camera AI"}</Button>}
    </div>
  </section>;
}
