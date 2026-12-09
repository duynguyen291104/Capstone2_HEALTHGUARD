"use client";

import { BellRing, Camera, CameraOff, Mic, MicOff, Phone, PhoneOff, ShieldCheck } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { Button, ErrorNotice, PageHeader } from "@/components/ui";
import { fallguardRequest, fallguardWebSocket } from "@/lib/fallguard";

type PublicCall = { call_id: string; event_id: string; status: string; [key: string]: unknown };
type IncomingCall = { call: PublicCall; join_token: string };
type CallSession = { callId: string; token: string };

function decodeRole(token: string) {
  try {
    const body = token.split(".")[0].replace(/-/g, "+").replace(/_/g, "/");
    return JSON.parse(atob(body + "=".repeat((4 - (body.length % 4)) % 4))).r as "home" | "caregiver" | null;
  } catch {
    return null;
  }
}

function NativeVideoCall({ session, onClose }: { session: CallSession; onClose: () => void }) {
  const localVideo = useRef<HTMLVideoElement>(null);
  const remoteVideo = useRef<HTMLVideoElement>(null);
  const localStream = useRef<MediaStream | null>(null);
  const peer = useRef<RTCPeerConnection | null>(null);
  const socket = useRef<WebSocket | null>(null);
  const pendingIce = useRef<RTCIceCandidateInit[]>([]);
  const [status, setStatus] = useState("Đang chuẩn bị cuộc gọi…");
  const [eventId, setEventId] = useState("");
  const [error, setError] = useState("");
  const [muted, setMuted] = useState(false);
  const [cameraOff, setCameraOff] = useState(false);
  const [connected, setConnected] = useState(false);
  const role = decodeRole(session.token);

  const send = useCallback((message: Record<string, unknown>) => {
    if (socket.current?.readyState === WebSocket.OPEN) socket.current.send(JSON.stringify(message));
  }, []);

  useEffect(() => {
    let active = true;
    let retryTimer = 0;
    let reconnects = 0;
    let iceServers: RTCIceServer[] = [];

    const headers = { "X-Call-Token": session.token };

    function release() {
      window.clearTimeout(retryTimer);
      peer.current?.close();
      peer.current = null;
      localStream.current?.getTracks().forEach((track) => track.stop());
      localStream.current = null;
      socket.current?.close();
      socket.current = null;
    }

    function makePeer() {
      peer.current?.close();
      const pc = new RTCPeerConnection({ iceServers });
      peer.current = pc;
      pendingIce.current = [];
      localStream.current?.getTracks().forEach((track) => pc.addTrack(track, localStream.current!));
      pc.onicecandidate = (event) => { if (event.candidate) send({ type: "ice", candidate: event.candidate.toJSON() }); };
      pc.ontrack = (event) => {
        if (remoteVideo.current) {
          remoteVideo.current.srcObject = event.streams[0];
          void remoteVideo.current.play().catch(() => undefined);
        }
      };
      pc.onconnectionstatechange = () => {
        if (pc.connectionState === "connected") {
          setConnected(true);
          setStatus("Đã kết nối");
          send({ type: "connected" });
        } else if (pc.connectionState === "failed") {
          setStatus("Mất kết nối video");
        }
      };
      return pc;
    }

    async function drainIce() {
      for (const candidate of pendingIce.current.splice(0)) await peer.current?.addIceCandidate(candidate).catch(() => undefined);
    }

    async function handleSignal(message: Record<string, unknown>) {
      if (message.type === "joined" || message.type === "state") {
        const call = message.call as PublicCall | undefined;
        if (call?.event_id) setEventId(call.event_id);
        if (call?.status === "RINGING") setStatus("Đang đổ chuông tại nhà…");
        if (call?.status === "ACTIVE") {
          setStatus("Đang thiết lập video…");
          if (role === "home") send({ type: "ready" });
        }
        if (call && !["RINGING", "ACTIVE"].includes(call.status)) {
          setStatus("Cuộc gọi đã kết thúc");
          release();
        }
      } else if (message.type === "ready" && role === "caregiver") {
        const pc = makePeer();
        const offer = await pc.createOffer();
        await pc.setLocalDescription(offer);
        send({ type: "offer", sdp: pc.localDescription?.toJSON() });
      } else if (message.type === "offer") {
        const pc = makePeer();
        await pc.setRemoteDescription(message.sdp as RTCSessionDescriptionInit);
        await drainIce();
        const answer = await pc.createAnswer();
        await pc.setLocalDescription(answer);
        send({ type: "answer", sdp: pc.localDescription?.toJSON() });
      } else if (message.type === "answer") {
        await peer.current?.setRemoteDescription(message.sdp as RTCSessionDescriptionInit);
        await drainIce();
      } else if (message.type === "ice") {
        const candidate = message.candidate as RTCIceCandidateInit;
        if (peer.current?.remoteDescription) await peer.current.addIceCandidate(candidate).catch(() => undefined);
        else pendingIce.current.push(candidate);
      } else if (message.type === "peer_left") {
        setStatus("Phía bên kia mất kết nối…");
      }
    }

    function openSocket() {
      if (!active) return;
      const ws = new WebSocket(fallguardWebSocket(`/v1/calls/ws?call_id=${encodeURIComponent(session.callId)}&token=${encodeURIComponent(session.token)}`));
      socket.current = ws;
      ws.onopen = () => { reconnects = 0; };
      ws.onmessage = (event) => { void handleSignal(JSON.parse(event.data)); };
      ws.onclose = (event) => {
        if (!active || event.code === 4401 || event.code === 4404) return;
        reconnects += 1;
        if (reconnects <= 8) retryTimer = window.setTimeout(openSocket, Math.min(500 * 2 ** reconnects, 6000));
      };
      ws.onerror = () => ws.close();
    }

    async function start() {
      if (!role) throw new Error("Mã tham gia cuộc gọi không hợp lệ.");
      const [call, ice] = await Promise.all([
        fallguardRequest<PublicCall>(`/v1/calls/${encodeURIComponent(session.callId)}`, { headers }),
        fallguardRequest<{ iceServers: RTCIceServer[] }>(`/v1/calls/${encodeURIComponent(session.callId)}/ice`, { headers }),
      ]);
      if (!active) return;
      setEventId(call.event_id);
      iceServers = ice.iceServers;
      setStatus("Đang xin quyền camera và micro…");
      let stream: MediaStream;
      try {
        stream = await navigator.mediaDevices.getUserMedia({ audio: true, video: true });
      } catch {
        stream = await navigator.mediaDevices.getUserMedia({ audio: true, video: false });
      }
      if (!active) { stream.getTracks().forEach((track) => track.stop()); return; }
      localStream.current = stream;
      if (localVideo.current) {
        localVideo.current.srcObject = stream;
        void localVideo.current.play().catch(() => undefined);
      }
      openSocket();
    }

    void start().catch((caught) => setError(caught instanceof Error ? caught.message : "Không bắt đầu được cuộc gọi"));
    return () => { active = false; release(); };
  }, [role, send, session.callId, session.token]);

  function toggleAudio() {
    const track = localStream.current?.getAudioTracks()[0];
    if (!track) return;
    track.enabled = !track.enabled;
    setMuted(!track.enabled);
  }

  function toggleCamera() {
    const track = localStream.current?.getVideoTracks()[0];
    if (!track) return;
    track.enabled = !track.enabled;
    setCameraOff(!track.enabled);
  }

  async function hangup() {
    try {
      await fallguardRequest(`/v1/calls/${encodeURIComponent(session.callId)}/hangup`, { method: "POST", headers: { "X-Call-Token": session.token }, body: "{}" });
    } finally {
      onClose();
    }
  }

  return <section className="fallguard-card fallguard-call">
    <div className="fallguard-section__heading"><div><h2>Cuộc gọi video</h2><p>{eventId ? `Sự kiện ${eventId}` : "Đang đọc thông tin cuộc gọi"}</p></div><span className={connected ? "status-dot status-dot--active" : "status-dot"}>{status}</span></div>
    {error ? <ErrorNotice message={error} /> : null}
    <div className="fallguard-call-video"><video ref={remoteVideo} autoPlay playsInline /><video ref={localVideo} autoPlay muted playsInline /></div>
    <div className="fallguard-actions fallguard-call-controls">
      <Button variant="secondary" onClick={toggleAudio}>{muted ? <MicOff size={17} /> : <Mic size={17} />} {muted ? "Bật mic" : "Tắt mic"}</Button>
      <Button variant="secondary" onClick={toggleCamera}>{cameraOff ? <CameraOff size={17} /> : <Camera size={17} />} {cameraOff ? "Bật camera" : "Tắt camera"}</Button>
      <Button variant="danger" onClick={() => void hangup()}><PhoneOff size={17} /> Kết thúc</Button>
    </div>
  </section>;
}

export function FallGuardHomeDevicePage() {
  const [armed, setArmed] = useState(false);
  const [connected, setConnected] = useState(false);
  const [incoming, setIncoming] = useState<IncomingCall | null>(null);
  const [callSession, setCallSession] = useState<CallSession | null>(() => {
    if (typeof window === "undefined") return null;
    const callId = new URLSearchParams(window.location.search).get("call");
    const token = new URLSearchParams(window.location.hash.slice(1)).get("t");
    return callId && callId !== "start" && token ? { callId, token } : null;
  });
  const [deviceToken, setDeviceToken] = useState(() => typeof window === "undefined" ? "" : window.localStorage.getItem("fg_device_token") ?? "");
  const [needsToken, setNeedsToken] = useState(false);
  const [error, setError] = useState("");
  const socket = useRef<WebSocket | null>(null);
  const audio = useRef<AudioContext | null>(null);
  const ringTimer = useRef<number | null>(null);

  const stopRinging = useCallback(() => {
    if (ringTimer.current != null) window.clearInterval(ringTimer.current);
    ringTimer.current = null;
  }, []);

  const beep = useCallback(() => {
    if (!audio.current) return;
    const oscillator = audio.current.createOscillator();
    const gain = audio.current.createGain();
    oscillator.frequency.value = 880;
    gain.gain.setValueAtTime(0.0001, audio.current.currentTime);
    gain.gain.exponentialRampToValueAtTime(0.2, audio.current.currentTime + 0.05);
    gain.gain.exponentialRampToValueAtTime(0.0001, audio.current.currentTime + 0.45);
    oscillator.connect(gain).connect(audio.current.destination);
    oscillator.start();
    oscillator.stop(audio.current.currentTime + 0.5);
  }, []);

  useEffect(() => {
    const query = new URLSearchParams(window.location.search);
    const hash = new URLSearchParams(window.location.hash.slice(1));
    const callId = query.get("call");
    const token = hash.get("t");
    if (callId === "start" && hash.get("e") && token) {
      void fallguardRequest<{ call: PublicCall; join_token: string }>("/v1/calls", { method: "POST", body: JSON.stringify({ event_id: hash.get("e"), start_token: token }) })
        .then((result) => {
          window.history.replaceState(null, "", `/giam-sat/thiet-bi-tai-nha?call=${encodeURIComponent(result.call.call_id)}#t=${encodeURIComponent(result.join_token)}`);
          setCallSession({ callId: result.call.call_id, token: result.join_token });
        })
        .catch((caught) => setError(caught instanceof Error ? caught.message : "Liên kết gọi video không hợp lệ"));
    }
  }, []);

  const connectDevice = useCallback((token: string) => {
    socket.current?.close();
    const ws = new WebSocket(fallguardWebSocket(`/v1/calls/device/ws?token=${encodeURIComponent(token)}`));
    socket.current = ws;
    ws.onopen = () => { setConnected(true); setNeedsToken(false); };
    ws.onmessage = (event) => {
      const message = JSON.parse(event.data) as { type: string; ringing?: IncomingCall[]; call?: PublicCall; join_token?: string; call_id?: string };
      const item = message.type === "hello" ? message.ringing?.[0] : message.type === "incoming" && message.call && message.join_token ? { call: message.call, join_token: message.join_token } : null;
      if (item) {
        setIncoming(item);
        beep();
        stopRinging();
        ringTimer.current = window.setInterval(beep, 1200);
        navigator.vibrate?.([400, 200, 400]);
      }
      if (message.type === "call_closed" && incoming?.call.call_id === message.call_id) {
        stopRinging();
        setIncoming(null);
      }
    };
    ws.onclose = (event) => {
      setConnected(false);
      if (event.code === 4401) setNeedsToken(true);
    };
    ws.onerror = () => ws.close();
  }, [beep, incoming?.call.call_id, stopRinging]);

  useEffect(() => () => { socket.current?.close(); stopRinging(); audio.current?.close(); }, [stopRinging]);

  function arm() {
    const AudioConstructor = window.AudioContext;
    if (!audio.current) audio.current = new AudioConstructor();
    void audio.current.resume();
    window.localStorage.setItem("fg_device_token", deviceToken);
    setArmed(true);
    connectDevice(deviceToken);
  }

  async function act(action: "accept" | "decline") {
    if (!incoming) return;
    stopRinging();
    try {
      await fallguardRequest(`/v1/calls/${encodeURIComponent(incoming.call.call_id)}/${action}`, { method: "POST", headers: { "X-Call-Token": incoming.join_token }, body: "{}" });
      if (action === "accept") {
        setCallSession({ callId: incoming.call.call_id, token: incoming.join_token });
        window.history.replaceState(null, "", `/giam-sat/thiet-bi-tai-nha?call=${encodeURIComponent(incoming.call.call_id)}#t=${encodeURIComponent(incoming.join_token)}`);
      }
      setIncoming(null);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Không xử lý được cuộc gọi");
    }
  }

  function closeCall() {
    setCallSession(null);
    window.history.replaceState(null, "", "/giam-sat/thiet-bi-tai-nha");
  }

  return <div className="fallguard-native">
    <PageHeader title="Thiết bị tại nhà" description="Nhận cuộc gọi video từ người chăm sóc khi có cảnh báo té ngã." action={<span className={connected ? "status-dot status-dot--active" : "status-dot"}>{connected ? "Thiết bị đang trực tuyến" : "Thiết bị chưa kết nối"}</span>} />
    {error ? <ErrorNotice message={error} /> : null}
    {callSession ? <NativeVideoCall session={callSession} onClose={closeCall} /> : incoming ? (
      <section className="fallguard-card fallguard-home-card fallguard-incoming" role="alertdialog" aria-live="assertive">
        <span className="fallguard-home-icon"><Phone size={30} /></span><h2>Cuộc gọi video đến</h2><p>Sự kiện {incoming.call.event_id}. Người chăm sóc muốn gọi video cho bạn.</p><div className="fallguard-actions"><Button onClick={() => void act("accept")}><Phone size={17} /> Trả lời</Button><Button variant="danger" onClick={() => void act("decline")}><PhoneOff size={17} /> Từ chối</Button></div>
      </section>
    ) : (
      <section className="fallguard-card fallguard-home-card">
        <span className="fallguard-home-icon"><BellRing size={30} /></span><h2>{armed ? "Thiết bị đã sẵn sàng" : "Bật chuông nhận cuộc gọi"}</h2><p>Giữ trang này mở trên máy tính bảng hoặc laptop đặt trong phòng. Camera và micro chỉ bật sau khi bạn trả lời cuộc gọi.</p>
        {needsToken ? <label className="fallguard-device-token"><span>Mã thiết bị</span><input type="password" value={deviceToken} onChange={(event) => setDeviceToken(event.target.value)} placeholder="Nhập mã thiết bị FallGuard" /></label> : null}
        <Button disabled={armed && connected} onClick={arm}><ShieldCheck size={17} /> {armed ? "Kết nối lại" : "Bật chuông & sẵn sàng"}</Button>
      </section>
    )}
  </div>;
}
