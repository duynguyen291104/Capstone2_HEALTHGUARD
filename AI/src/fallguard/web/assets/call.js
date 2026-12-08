/* Video call page: one WebRTC peer connection, signalled over the FallGuard WebSocket.
   Roles: "caregiver" makes the offer, "home" answers. Tokens live in the URL fragment so
   they are not sent to the server in the request line or leaked through Referer. */
const $ = (selector) => document.querySelector(selector);
const params = new URLSearchParams(location.hash.slice(1));
const callId = location.pathname.split("/").filter(Boolean).pop();
const token = params.get("t") || "";

const ui = {
  pill: $("#callPill"), status: $("#callStatus"), remote: $("#remoteVideo"), local: $("#localVideo"),
  box: document.querySelector(".call-video"), title: $("#placeholderTitle"), text: $("#placeholderText"),
  timer: $("#callTimer"), event: $("#callEvent"), mute: $("#muteButton"), camera: $("#cameraButton"),
  hangup: $("#hangupButton"), checked: $("#checkedButton"), note: $("#callNote"), back: $("#backLink"),
  toast: $("#toast"),
};

// Read-only view of the connection for diagnostics and automated tests.
window.__call = { state: "init", connection: "new", role: null, error: null, generation: 0, socketOpen: false, reconnects: 0 };

const call = { role: null, ws: null, pc: null, local: null, pendingIce: [], connectedAt: null, timer: null, ended: false, eventId: null, active: false, peerLeft: false };

function showToast(message) {
  ui.toast.textContent = message;
  ui.toast.classList.add("show");
  window.clearTimeout(showToast.timer);
  showToast.timer = window.setTimeout(() => ui.toast.classList.remove("show"), 3200);
}

function setStatus(text, tone) {
  ui.status.textContent = text;
  ui.pill.classList.toggle("online", tone === "ok");
  ui.pill.classList.toggle("offline", tone === "bad");
}

function setPlaceholder(title, text) {
  ui.title.textContent = title;
  ui.text.textContent = text;
}

function decodeRole(value) {
  try {
    const body = value.split(".")[0].replace(/-/g, "+").replace(/_/g, "/");
    return JSON.parse(atob(body + "=".repeat((4 - (body.length % 4)) % 4))).r || null;
  } catch { return null; }
}

async function api(path, options = {}) {
  const response = await fetch(path, { ...options, headers: { "Content-Type": "application/json", "X-Call-Token": token, ...(options.headers || {}) } });
  let body = {};
  try { body = await response.json(); } catch { /* empty body */ }
  if (!response.ok) throw new Error(body.detail || `HTTP ${response.status}`);
  return body;
}

function releaseMedia() {
  window.clearInterval(call.timer);
  if (call.pc) call.pc.close();
  if (call.local) call.local.getTracks().forEach((track) => track.stop());
  ui.local.classList.add("hidden");
}

function fail(message) {
  releaseMedia();  // never leave the camera or microphone on after an error
  window.__call.error = message;
  window.__call.state = "error";
  setStatus(message, "bad");
  setPlaceholder("Không thể bắt đầu cuộc gọi", message);
  ui.hangup.classList.add("hidden");
  ui.back.classList.remove("hidden");
}

/* ---- start mode: /call/start#e=<event>&t=<start token> (Telegram link) ------------- */
async function startFromLink() {
  setStatus("Đang tạo cuộc gọi…");
  try {
    const response = await fetch("/v1/calls", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ event_id: params.get("e") || "", start_token: params.get("t") || "" }),
    });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(body.detail || `HTTP ${response.status}`);
    location.replace(body.caregiver_url);
  } catch (error) {
    fail(`Liên kết không hợp lệ hoặc đã hết hạn (${error.message}).`);
  }
}

/* ---- call mode -------------------------------------------------------------------- */
function formatTime(seconds) {
  const s = Math.max(0, Math.floor(seconds));
  return `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
}

function startTimer() {
  if (call.connectedAt) return;
  call.connectedAt = Date.now();
  call.timer = window.setInterval(() => { ui.timer.textContent = formatTime((Date.now() - call.connectedAt) / 1000); }, 500);
}

async function getLocalMedia() {
  try {
    return await navigator.mediaDevices.getUserMedia({ audio: true, video: true });
  } catch (first) {
    try {
      showToast("Không bật được camera — tiếp tục chỉ với âm thanh.");
      return await navigator.mediaDevices.getUserMedia({ audio: true, video: false });
    } catch (second) {
      throw new Error("Cần cho phép micro (và camera) để thực hiện cuộc gọi.");
    }
  }
}

function send(message) {
  if (call.ws && call.ws.readyState === WebSocket.OPEN) call.ws.send(JSON.stringify(message));
}

function makePeer(iceServers) {
  if (call.pc) call.pc.close();
  const pc = new RTCPeerConnection({ iceServers });
  call.pc = pc;
  window.__call.generation += 1;
  window.__call.connection = "new";
  call.pendingIce = [];
  call.local.getTracks().forEach((track) => pc.addTrack(track, call.local));
  pc.onicecandidate = (event) => { if (event.candidate) send({ type: "ice", candidate: event.candidate }); };
  pc.ontrack = (event) => {
    if (ui.remote.srcObject !== event.streams[0]) ui.remote.srcObject = event.streams[0];
    ui.box.classList.add("connected");
    ui.remote.play().catch(() => {});
  };
  pc.onconnectionstatechange = () => {
    window.__call.connection = pc.connectionState;
    if (pc.connectionState === "connected") {
      setStatus("Đã kết nối", "ok");
      startTimer();
      send({ type: "connected" });
    } else if (pc.connectionState === "failed") {
      setStatus("Mất kết nối video", "bad");
      showToast("Không thiết lập được đường truyền. Thử gọi lại hoặc liên hệ trực tiếp.");
    } else if (pc.connectionState === "disconnected") {
      setStatus("Kết nối chập chờn…");
    }
  };
  return pc;
}

async function drainIce() {
  for (const candidate of call.pendingIce.splice(0)) await call.pc.addIceCandidate(candidate).catch(() => {});
}

async function makeOffer() {
  const pc = makePeer(call.iceServers);
  const offer = await pc.createOffer();
  await pc.setLocalDescription(offer);
  send({ type: "offer", sdp: pc.localDescription });
}

async function handleOffer(message) {
  const pc = makePeer(call.iceServers);
  await pc.setRemoteDescription(message.sdp);
  await drainIce();
  const answer = await pc.createAnswer();
  await pc.setLocalDescription(answer);
  send({ type: "answer", sdp: pc.localDescription });
}

function applyCallState(state) {
  window.__call.state = state.status;
  call.eventId = state.event_id;
  ui.event.textContent = state.event_id ? `SỰ KIỆN ${state.event_id}` : "";
  if (state.status === "RINGING") {
    setStatus("Đang đổ chuông tại nhà…");
    setPlaceholder("Đang gọi tới thiết bị tại nhà", "Đợi người ở nhà trả lời. Cảnh báo té ngã vẫn đang được theo dõi.");
  } else if (state.status === "ACTIVE") {
    call.active = true;
    if (!call.connectedAt) setStatus("Đã trả lời — đang thiết lập video…");
    if (call.role === "home") send({ type: "ready" });
  } else {
    endCall(state);
  }
}

function endCall(state) {
  if (call.ended) return;
  call.ended = true;
  window.__call.state = state.status;
  releaseMedia();
  ui.box.classList.remove("connected");
  const reasons = {
    ENDED: "Cuộc gọi đã kết thúc", DECLINED: "Người ở nhà đã từ chối", MISSED: "Không ai trả lời",
    CANCELLED: "Cuộc gọi đã bị hủy", FAILED: "Cuộc gọi bị gián đoạn",
  };
  const text = reasons[state.status] || "Cuộc gọi đã kết thúc";
  setStatus(text, state.status === "ENDED" ? "ok" : "bad");
  setPlaceholder(text, call.role === "caregiver" && ["MISSED", "DECLINED", "FAILED"].includes(state.status)
    ? "Cảnh báo vẫn chưa được xác nhận và hệ thống tiếp tục nhắc lại. Hãy liên hệ hoặc kiểm tra trực tiếp."
    : "Bạn có thể đóng trang này.");
  ui.hangup.classList.add("hidden");
  ui.mute.disabled = ui.camera.disabled = true;
  ui.back.href = call.role === "home" ? "/home" : "/";
  ui.back.classList.remove("hidden");
  if (call.ws) call.ws.close();
}

function handleMessage(message) {
  switch (message.type) {
    case "joined":
      applyCallState(message.call);
      break;
    case "state":
      applyCallState(message.call);
      break;
    case "peer_joined":
      if (call.role === "home" && call.active) send({ type: "ready" });
      break;
    case "ready":
      // The answerer may announce itself twice (on joining and when we join); only the
      // first announcement, or one after it reconnected, starts a negotiation.
      if (call.role === "caregiver" && (!call.pc || !call.pc.localDescription || call.peerLeft)) {
        call.peerLeft = false;
        makeOffer().catch((error) => fail(`Lỗi tạo kết nối: ${error.message}`));
      }
      break;
    case "offer":
      handleOffer(message).catch((error) => fail(`Lỗi nhận cuộc gọi: ${error.message}`));
      break;
    case "answer":
      call.pc.setRemoteDescription(message.sdp).then(drainIce).catch((error) => fail(`Lỗi kết nối: ${error.message}`));
      break;
    case "ice":
      if (call.pc && call.pc.remoteDescription) call.pc.addIceCandidate(message.candidate).catch(() => {});
      else call.pendingIce.push(message.candidate);
      break;
    case "peer_left":
      call.peerLeft = true;
      if (!call.ended) { setStatus("Phía bên kia mất kết nối…"); showToast("Phía bên kia đã rời cuộc gọi."); }
      break;
    case "replaced":
      setStatus("Cuộc gọi đã mở ở cửa sổ khác", "bad");
      call.ended = true;
      break;
    case "error":
      showToast(`Lỗi tín hiệu: ${message.code}`);
      break;
    default:
      break;
  }
}

function bindControls() {
  ui.mute.disabled = ui.camera.disabled = false;
  ui.mute.addEventListener("click", () => {
    const track = call.local.getAudioTracks()[0];
    if (!track) return;
    track.enabled = !track.enabled;
    ui.mute.textContent = track.enabled ? "🎙 Tắt mic" : "🔇 Bật mic";
    ui.mute.classList.toggle("off", !track.enabled);
  });
  ui.camera.addEventListener("click", () => {
    const track = call.local.getVideoTracks()[0];
    if (!track) return showToast("Thiết bị này không có camera.");
    track.enabled = !track.enabled;
    ui.camera.textContent = track.enabled ? "📷 Tắt camera" : "🚫 Bật camera";
    ui.camera.classList.toggle("off", !track.enabled);
  });
  ui.hangup.addEventListener("click", async () => {
    ui.hangup.disabled = true;
    try { await api(`/v1/calls/${callId}/hangup`, { method: "POST", body: "{}" }); } catch (error) { showToast(error.message); }
  });
  if (call.role === "caregiver") {
    ui.checked.classList.remove("hidden");
    ui.checked.addEventListener("click", async () => {
      if (!call.eventId) return;
      try {
        await fetch(`/v1/events/${encodeURIComponent(call.eventId)}/acknowledge`, {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ resolution: "acknowledged", by: "Video call" }),
        });
        ui.checked.disabled = true;
        ui.checked.textContent = "✅ Đã ghi nhận";
        showToast("Đã đánh dấu sự kiện là đã kiểm tra.");
      } catch { showToast("Không thể ghi nhận lúc này."); }
    });
  }
}

async function joinCall() {
  call.role = decodeRole(token);
  window.__call.role = call.role;
  if (!token || !call.role) return fail("Thiếu hoặc sai mã tham gia cuộc gọi.");
  ui.local.classList.remove("hidden");
  try {
    const [info, ice] = await Promise.all([api(`/v1/calls/${callId}`), api(`/v1/calls/${callId}/ice`)]);
    call.iceServers = ice.iceServers;
    call.eventId = info.event_id;
    ui.event.textContent = `SỰ KIỆN ${info.event_id}`;
    setStatus("Đang xin quyền camera và micro…");
    call.local = await getLocalMedia();
    ui.local.srcObject = call.local;
    if (!call.local.getVideoTracks().length) ui.local.classList.add("hidden");
  } catch (error) {
    return fail(error.message);
  }
  bindControls();
  call.retries = 0;
  window.__call.dropSocket = () => { if (call.ws) call.ws.close(); };  // diagnostics / tests
  window.__call.mediaActive = () => !!call.local && call.local.getTracks().some((t) => t.readyState === "live");
  openSocket();
}

function openSocket() {
  const scheme = location.protocol === "https:" ? "wss" : "ws";
  const socket = new WebSocket(`${scheme}://${location.host}/v1/calls/ws?call_id=${encodeURIComponent(callId)}&token=${encodeURIComponent(token)}`);
  call.ws = socket;
  socket.addEventListener("open", () => { call.retries = 0; window.__call.socketOpen = true; });
  socket.addEventListener("message", (event) => { try { handleMessage(JSON.parse(event.data)); } catch (error) { console.error(error); } });
  socket.addEventListener("close", (event) => {
    window.__call.socketOpen = false;
    if (call.ended || call.ws !== socket) return;
    if (event.code === 4401) return fail("Liên kết không hợp lệ hoặc đã hết hạn.");
    if (event.code === 4404) return endCall({ status: "FAILED" });  // e.g. the server restarted
    // A dropped signalling socket must not end a call whose media is still flowing: retry.
    if (call.retries >= 8) return fail("Mất kết nối tới máy chủ. Hãy tải lại trang để vào lại cuộc gọi.");
    call.retries += 1;
    window.__call.reconnects += 1;
    if (!call.connectedAt) setStatus("Mất kết nối tín hiệu — đang thử lại…");
    window.setTimeout(openSocket, Math.min(500 * 2 ** call.retries, 6000));
  });
}

if (callId === "start") startFromLink(); else joinCall();
