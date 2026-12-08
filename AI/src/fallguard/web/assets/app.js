const $ = (selector) => document.querySelector(selector);
const state = { selectedFile: null, events: [] };

const ui = {
  status: $("#systemStatus"),
  form: $("#uploadForm"),
  input: $("#videoInput"),
  dropzone: $("#dropzone"),
  selectedFile: $("#selectedFile"),
  urfdPreview: $("#urfdPreview"),
  button: $("#analyzeButton"),
  empty: $("#emptyResult"),
  result: $("#resultContent"),
  processing: $("#processing"),
  error: $("#errorBox"),
  timeline: $("#timeline"),
  eventRows: $("#eventRows"),
  dialog: $("#feedbackDialog"),
  feedbackForm: $("#feedbackForm"),
  toast: $("#toast"),
};

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (character) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#039;",
  })[character]);
}

function showToast(message) {
  ui.toast.textContent = message;
  ui.toast.classList.add("show");
  window.clearTimeout(showToast.timer);
  showToast.timer = window.setTimeout(() => ui.toast.classList.remove("show"), 2800);
}

async function api(path, options = {}) {
  const headers = new Headers(options.headers);
  if (window.healthguardContext) headers.set("X-HealthGuard-Context", window.healthguardContext);
  options = { ...options, headers };
  const response = await fetch(path, options);
  let body;
  try { body = await response.json(); } catch { body = {}; }
  if (!response.ok) {
    const detail = Array.isArray(body.detail)
      ? body.detail.map((item) => item.msg).join(", ")
      : body.detail;
    throw new Error(detail || `HTTP ${response.status}`);
  }
  return body;
}

async function bootstrap() {
  try {
    const [health, model, metrics] = await Promise.all([
      api("/health"), api("/v1/model"), api("/v1/metrics/summary"),
    ]);
    $("#heroModel").textContent = `${model.name} · ${model.version}`;
    if (model.fallback) $("#heroState").textContent = "SAFE MODE";
    renderMetrics(metrics);
  } catch (error) {
    // the shared shell owns the status pill
  }
  await loadEvents();
}

function renderMetrics(metrics) {
  $("#metricTotal").textContent = metrics.total_events ?? 0;
  $("#metricHigh").textContent = metrics.high_risk ?? 0;
  $("#metricRecovered").textContent = metrics.recovered ?? 0;
  $("#metricInactive").textContent = `${Number(metrics.average_inactive_seconds || 0).toFixed(1)}s`;
}

function pickFile(file) {
  if (!file) return;
  state.selectedFile = file;
  ui.selectedFile.textContent = `${file.name} · ${(file.size / 1024 / 1024).toFixed(1)} MB`;
  ui.urfdPreview.checked = /URFD|^(fall|adl)-\d+/i.test(file.name);
}

ui.input.addEventListener("change", () => pickFile(ui.input.files[0]));
["dragenter", "dragover"].forEach((name) => ui.dropzone.addEventListener(name, (event) => {
  event.preventDefault();
  ui.dropzone.classList.add("dragging");
}));
["dragleave", "drop"].forEach((name) => ui.dropzone.addEventListener(name, (event) => {
  event.preventDefault();
  ui.dropzone.classList.remove("dragging");
}));
ui.dropzone.addEventListener("drop", (event) => pickFile(event.dataTransfer.files[0]));

ui.form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const file = state.selectedFile || ui.input.files[0];
  if (!file) return showToast("Hãy chọn một video trước.");
  const form = new FormData();
  form.append("file", file);
  const camera = encodeURIComponent($("#cameraId").value.trim() || "UPLOAD");
  const person = $("#personId").value.trim();
  const query = `camera_id=${camera}`
    + `${person ? `&person_id=${encodeURIComponent(person)}` : ""}`
    + `&urfd_preview=${ui.urfdPreview.checked}`;
  setResultMode("processing");
  ui.button.disabled = true;
  try {
    const result = await api(`/v1/predict/video?${query}`, { method: "POST", body: form });
    renderResult(result);
    setResultMode("result");
    showToast("Phân tích hoàn tất.");
    await Promise.all([loadEvents(), refreshMetrics()]);
  } catch (error) {
    ui.error.textContent = `Không thể phân tích: ${error.message}`;
    setResultMode("error");
  } finally {
    ui.button.disabled = false;
  }
});

function setResultMode(mode) {
  ui.empty.classList.toggle("hidden", mode !== "empty");
  ui.result.classList.toggle("hidden", mode !== "result");
  ui.processing.classList.toggle("hidden", mode !== "processing");
  ui.error.classList.toggle("hidden", mode !== "error");
}

function renderResult(result) {
  const timeline = result.timeline || [];
  const last = timeline.at(-1);
  const event = last?.event;
  const finalState = event?.state || (result.events?.at(-1)?.state) || "NORMAL";
  const risk = event?.risk_level || (result.events?.at(-1)?.risk_level) || "LOW";
  $("#resultState").textContent = finalState;
  $("#resultState").style.color = risk === "HIGH" ? "var(--coral)" : risk === "MEDIUM" ? "var(--amber)" : "var(--mint)";
  $("#resultRisk").textContent = risk;
  $("#riskRing").style.borderTopColor = risk === "HIGH" ? "var(--coral)" : risk === "MEDIUM" ? "var(--amber)" : "var(--mint)";
  $("#resultFrames").textContent = Number(result.frame_count || 0).toLocaleString("vi-VN");
  $("#resultPoses").textContent = Number(result.pose_frame_count || 0).toLocaleString("vi-VN");
  $("#resultFps").textContent = `${Number(result.processing_fps || 0).toFixed(1)} FPS`;
  $("#timelineCount").textContent = `${timeline.length} mốc`;
  ui.timeline.innerHTML = timeline.slice(-100).map((point) => {
    const level = point.event?.risk_level?.toLowerCase() || "low";
    const title = `${(point.timestamp_ms / 1000).toFixed(1)}s · ${point.event?.state || "NORMAL"}`;
    return `<span class="timeline-dot ${escapeHtml(level)}" title="${escapeHtml(title)}"></span>`;
  }).join("") || '<span class="timeline-dot" title="Không phát hiện pose"></span>';
  setLink("#videoLink", result.output_video_url);
  setLink("#jsonLink", result.events_json_url);
  $("#heroState").textContent = finalState;
}

function setLink(selector, url) {
  const link = $(selector);
  link.classList.toggle("hidden", !url);
  if (url) link.href = url;
}

async function refreshMetrics() {
  try { renderMetrics(await api("/v1/metrics/summary")); } catch {}
}

async function loadEvents() {
  try {
    const response = await api("/v1/events?limit=25");
    state.events = response.items || [];
    renderEvents(state.events);
  } catch {
    ui.eventRows.innerHTML = '<tr><td class="loading-row" colspan="6">Không thể tải lịch sử sự kiện.</td></tr>';
  }
}

function renderEvents(events) {
  if (!events.length) {
    ui.eventRows.innerHTML = '<tr><td class="loading-row" colspan="6">Chưa có sự kiện được xác nhận.</td></tr>';
    return;
  }
  ui.eventRows.innerHTML = events.map((event) => {
    const timestamp = event.created_at ? new Date(event.created_at).toLocaleString("vi-VN") : `${event.timestamp_ms} ms`;
    const riskClass = event.risk_level === "HIGH" ? "high" : event.risk_level === "MEDIUM" ? "medium" : "";
    const ack = event.acknowledgement;
    const ackText = ack
      ? `${{ acknowledged: "Đã kiểm tra", false_alarm: "Cảnh báo giả", recovered: "Tự đứng dậy" }[ack.status] || ack.status}${ack.by ? ` · ${ack.by}` : ""}`
      : null;
    const level = event.escalation_level ? ` · nhắc ${event.escalation_level}` : "";
    const feedback = event.feedback
      ? escapeHtml(event.feedback.label.replace("_", " "))
      : (ackText
        ? `${escapeHtml(ackText)}<small>${escapeHtml(level.replace(" · ", ""))}</small>`
        : `<button class="feedback-button" data-event="${escapeHtml(event.event_id)}">Đánh giá</button>`)
        + (!ackText && event.escalation_level ? `<small>Chưa ai xác nhận${escapeHtml(level)}</small>` : "");
    const score = event.metadata?.risk_score;
    const scoreText = score == null ? "" : ` · ${Math.round(score)}`;
    return `<tr>
      <td>${escapeHtml(timestamp)}</td>
      <td><strong>${escapeHtml(event.event_id)}</strong><small>${escapeHtml(event.camera_id || "—")}</small></td>
      <td><span class="badge">${escapeHtml(event.state)}</span></td>
      <td><span class="badge ${riskClass}">${escapeHtml(event.risk_level)}${escapeHtml(scoreText)}</span></td>
      <td>${Number(event.inactive_seconds || 0).toFixed(1)}s</td>
      <td>${feedback}</td>
    </tr>`;
  }).join("");
}

ui.eventRows.addEventListener("click", (event) => {
  const button = event.target.closest("[data-event]");
  if (!button) return;
  $("#feedbackEventId").value = button.dataset.event;
  ui.dialog.showModal();
});

ui.feedbackForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const eventId = $("#feedbackEventId").value;
  try {
    await api(`/v1/events/${encodeURIComponent(eventId)}/feedback`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        label: $("#feedbackLabel").value,
        notes: $("#feedbackNotes").value.trim() || null,
      }),
    });
    ui.dialog.close();
    showToast("Đã lưu phản hồi.");
    await Promise.all([loadEvents(), refreshMetrics()]);
  } catch (error) {
    showToast(`Không lưu được: ${error.message}`);
  }
});

$("#refreshEvents").addEventListener("click", () => Promise.all([loadEvents(), refreshMetrics()]));
bootstrap();

/* ------------------------------------------------------------------------
   Live monitor: WebSocket status feed, MJPEG video, risk explanation,
   alert banner with acknowledgement and escalation countdown.
------------------------------------------------------------------------ */
const live = {
  socket: null,
  retry: 0,
  points: [],
  maxPoints: 120,
  session: { state: "idle", running: false },
  alertEventId: null,
  escalations: [],
  escalationsAt: 0,
};

const liveUi = {
  conn: $("#liveConn"),
  img: $("#liveVideo"),
  placeholder: $("#livePlaceholder"),
  badge: $("#liveBadge"),
  source: $("#liveSource"),
  camera: $("#liveCamera"),
  urfd: $("#liveUrfd"),
  loop: $("#liveLoop"),
  start: $("#liveStart"),
  stop: $("#liveStop"),
  card: $("#riskCard"),
  score: $("#riskScore"),
  band: $("#riskBand"),
  fill: $("#riskFill"),
  reasons: $("#liveReasons"),
  chart: $("#liveChart"),
  banner: $("#alertBanner"),
  bannerTitle: $("#alertTitle"),
  bannerDetail: $("#alertDetail"),
  ack: $("#ackButton"),
  falseAlarm: $("#falseButton"),
  escBox: $("#escalationBox"),
  escRows: $("#escalationRows"),
  escCount: $("#escalationCount"),
};

const BAND_VI = { LOW: "THẤP", MEDIUM: "TRUNG BÌNH", HIGH: "CAO" };
const ACTIVITY_VI = {
  STANDING: "Đứng", WALKING: "Đi bộ", SITTING: "Ngồi", BENDING: "Cúi người",
  FALLING: "Đang ngã", LYING_STILL: "Nằm bất động",
};
const POSTURE_VI = { UPRIGHT: "Đứng thẳng", TRANSITION: "Chuyển tư thế", LYING: "Nằm" };

function setLiveConnection(online) {
  liveUi.conn.classList.toggle("online", online);
  liveUi.conn.classList.toggle("offline", !online);
  liveUi.conn.querySelector("span").textContent = online ? "Đang nhận dữ liệu trực tiếp" : "Mất kết nối — đang thử lại";
}

function connectLive() {
  const scheme = location.protocol === "https:" ? "wss" : "ws";
  const socket = new WebSocket(`${scheme}://${location.host}/v1/live/ws`);
  live.socket = socket;
  socket.addEventListener("open", () => { live.retry = 0; setLiveConnection(true); });
  socket.addEventListener("message", (event) => {
    try { handleLiveMessage(JSON.parse(event.data)); } catch (error) { console.error(error); }
  });
  socket.addEventListener("close", () => {
    setLiveConnection(false);
    live.retry = Math.min(live.retry + 1, 6);
    window.setTimeout(connectLive, 600 * 2 ** live.retry);
  });
  socket.addEventListener("error", () => socket.close());
}

function handleLiveMessage(message) {
  switch (message.type) {
    case "hello":
      live.points = (message.history || []).slice(-live.maxPoints);
      applySession(message.session || {});
      if (message.latest) renderStatus(message.latest);
      setEscalations(message.escalations || []);
      restorePendingAlert(message.alerts || [], message.escalations || []);
      drawChart();
      break;
    case "session":
      applySession(message);
      break;
    case "status":
      pushPoint(message);
      renderStatus(message);
      break;
    case "alert":
      showAlert(message.event);
      showToast("🚨 Đã xác nhận té ngã — cảnh báo đã được gửi.");
      Promise.all([loadEvents(), refreshMetrics()]);
      break;
    case "escalation":
      showToast(`⏰ Nhắc lại lần ${message.step} (${message.target === "primary" ? "người liên hệ chính" : "người liên hệ dự phòng"}).`);
      break;
    case "escalations":
      setEscalations(message.active || []);
      break;
    case "call":
      onCallMessage(message.call);
      break;
    case "devices":
      setDevices(message.online);
      break;
    case "resolved":
      resolveBanner(message);
      Promise.all([loadEvents(), refreshMetrics()]);
      break;
    default:
      break;
  }
}

function applySession(session) {
  live.session = session;
  const running = Boolean(session.running);
  liveUi.start.disabled = running;
  liveUi.stop.disabled = !running;
  liveUi.img.classList.toggle("hidden", !(running || session.frames > 0));
  liveUi.placeholder.classList.toggle("hidden", running || session.frames > 0);
  // Reload the picture only when the session or its running flag changed, so the
  // start response and the WebSocket "session" message do not restart the stream twice.
  const imageKey = `${session.started_at || ""}|${running}`;
  if (live.imageKey !== imageKey) {
    live.imageKey = imageKey;
    if (running) {
      liveUi.img.src = `/v1/live/stream.mjpg?t=${Date.now()}`;
    } else if (session.frames > 0) {
      liveUi.img.src = `/v1/live/frame.jpg?t=${Date.now()}`;
    }
  }
  if (session.state === "error") showToast(`Phiên giám sát lỗi: ${session.error || "không rõ"}`);
  if (!running && session.state === "ended") liveUi.badge.textContent = "ĐÃ KẾT THÚC";
  if (!running && session.state === "stopped") liveUi.badge.textContent = "ĐÃ DỪNG";
}

function pushPoint(status) {
  live.points.push({ t: status.timestamp_ms, p: status.smoothed_fall_probability ?? null, r: status.risk_score ?? null, s: status.state });
  if (live.points.length > live.maxPoints) live.points.shift();
  drawChart();
}

function renderStatus(status) {
  const band = status.risk_band || "LOW";
  const score = Math.round(Number(status.risk_score ?? 0));
  liveUi.score.textContent = score;
  liveUi.band.textContent = BAND_VI[band] || band;
  liveUi.card.dataset.band = band.toLowerCase();
  liveUi.fill.style.width = `${Math.min(100, Math.max(0, score))}%`;
  liveUi.badge.textContent = status.state === "WARMING_UP" ? "ĐANG KHỞI ĐỘNG" : status.state;
  liveUi.badge.dataset.risk = status.risk_level || "LOW";
  const probability = status.smoothed_fall_probability;
  $("#statProb").textContent = probability == null ? "—" : `${(probability * 100).toFixed(0)}%`;
  $("#statPosture").textContent = POSTURE_VI[status.posture] || status.posture || "—";
  $("#statActivity").textContent = status.activity
    ? `${ACTIVITY_VI[status.activity] || status.activity} ${Math.round((status.activity_probability || 0) * 100)}%`
    : "—";
  $("#statInactive").textContent = status.inactive_seconds == null ? "—" : `${Number(status.inactive_seconds).toFixed(1)}s`;
  $("#statPose").textContent = status.pose_quality == null ? "—" : `${Math.round(status.pose_quality * 100)}%`;
  $("#statFrames").textContent = Number(status.frames || 0).toLocaleString("vi-VN");
  $("#heroState").textContent = status.state === "WARMING_UP" ? "NORMAL" : status.state;
  renderReasons(status.explanation || [], status.state);
}

function renderReasons(lines, state) {
  if (!lines.length) {
    liveUi.reasons.innerHTML = `<li class="muted">${state === "WARMING_UP" ? "Đang thu thập khung hình đầu tiên…" : "Chưa có dự đoán."}</li>`;
    return;
  }
  liveUi.reasons.innerHTML = lines.map((line, index) => {
    const negative = /\(-\d/.test(line);
    const cls = index === 0 ? "head" : negative ? "minus" : "";
    return `<li class="${cls}">${escapeHtml(line)}</li>`;
  }).join("");
}

function drawChart() {
  const canvas = liveUi.chart;
  const ratio = window.devicePixelRatio || 1;
  const width = canvas.clientWidth || 520;
  const height = canvas.clientHeight || 120;
  if (canvas.width !== Math.round(width * ratio)) canvas.width = Math.round(width * ratio);
  if (canvas.height !== Math.round(height * ratio)) canvas.height = Math.round(height * ratio);
  const ctx = canvas.getContext("2d");
  ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
  ctx.clearRect(0, 0, width, height);
  const pad = 6;
  const y = (value) => height - pad - Math.min(1, Math.max(0, value)) * (height - pad * 2);
  ctx.strokeStyle = "rgba(20,50,80,.14)";
  ctx.setLineDash([4, 4]);
  [0.5, 0.86].forEach((level) => { ctx.beginPath(); ctx.moveTo(0, y(level)); ctx.lineTo(width, y(level)); ctx.stroke(); });
  ctx.setLineDash([]);
  const total = Math.max(live.points.length - 1, 1);
  const x = (index) => pad + (index / total) * (width - pad * 2);
  const trace = (key, scale, color) => {
    ctx.beginPath();
    ctx.strokeStyle = color;
    ctx.lineWidth = 2;
    let drawing = false;
    live.points.forEach((point, index) => {
      const value = point[key];
      if (value == null) { drawing = false; return; }
      const px = x(index);
      const py = y(value / scale);
      if (drawing) ctx.lineTo(px, py); else ctx.moveTo(px, py);
      drawing = true;
    });
    ctx.stroke();
  };
  trace("r", 100, "#b7791f");
  trace("p", 1, "#0a8f63");
}

function restorePendingAlert(alerts, escalations) {
  // A page opened (or refreshed) after a fall must still show the unanswered alert.
  const pending = new Set(escalations.map((row) => row.event_id));
  const latest = [...alerts].reverse().find((item) => item.type === "alert" && pending.has(item.event?.event_id));
  if (latest) showAlert(latest.event);
}

function showAlert(event) {
  if (!event) return;
  live.alertEventId = event.event_id;
  liveUi.banner.classList.remove("hidden", "resolved");
  liveUi.bannerTitle.textContent = "🚨 PHÁT HIỆN TÉ NGÃ";
  const score = event.metadata?.risk_score;
  liveUi.bannerDetail.textContent = `${event.event_id} · ${event.camera_id || "—"}`
    + (score != null ? ` · rủi ro ${Math.round(score)}/100` : "")
    + " · chưa có ai xác nhận";
  liveUi.ack.classList.remove("hidden");
  liveUi.falseAlarm.classList.remove("hidden");
}

function resolveBanner(message) {
  if (message.event_id !== live.alertEventId) return;
  const text = {
    acknowledged: "đã được xác nhận",
    false_alarm: "được đánh dấu cảnh báo giả",
    recovered: "— người đã tự đứng dậy",
  }[message.status] || "đã được xử lý";
  liveUi.banner.classList.add("resolved");
  liveUi.bannerTitle.textContent = "✅ Sự kiện đã xử lý";
  liveUi.bannerDetail.textContent = `${message.event_id} ${text}${message.by ? ` bởi ${message.by}` : ""}.`;
  liveUi.ack.classList.add("hidden");
  liveUi.falseAlarm.classList.add("hidden");
  window.setTimeout(() => {
    if (live.alertEventId === message.event_id) liveUi.banner.classList.add("hidden");
  }, 12000);
}

async function resolveAlert(resolution) {
  if (!live.alertEventId) return;
  try {
    await api(`/v1/events/${encodeURIComponent(live.alertEventId)}/acknowledge`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ resolution, by: "Dashboard" }),
    });
  } catch (error) {
    showToast(`Không thể ghi nhận: ${error.message}`);
  }
}

function setEscalations(rows) {
  live.escalations = rows;
  live.escalationsAt = Date.now();
  renderEscalations();
}

function renderEscalations() {
  const rows = live.escalations;
  liveUi.escBox.classList.toggle("hidden", !rows.length);
  if (!rows.length) {
    liveUi.escRows.innerHTML = "";
    return;
  }
  const waited = (Date.now() - live.escalationsAt) / 1000;
  liveUi.escCount.textContent = `${rows.length} sự kiện`;
  liveUi.escRows.innerHTML = rows.map((row) => {
    const left = row.next_step_in_seconds == null ? null : Math.max(0, row.next_step_in_seconds - waited);
    const next = left == null
      ? "đã gửi hết các bước"
      : `bước ${row.steps_fired + 1}/${row.steps_total} (${row.next_target === "primary" ? "liên hệ chính" : "liên hệ dự phòng"}) sau <span class="count">${Math.ceil(left)}s</span>`;
    return `<div class="escalation-row"><strong>${escapeHtml(row.event_id)}</strong><span>${next}</span></div>`;
  }).join("");
}

async function loadLiveSources() {
  try {
    const sources = await api("/v1/live/sources");
    const options = [`<option value="0">Webcam 0</option>`]
      .concat((sources.videos || []).map((video) => `<option value="${escapeHtml(video.path)}">${escapeHtml(video.name)}</option>`));
    liveUi.source.innerHTML = options.join("");
  } catch {
    liveUi.source.innerHTML = `<option value="0">Webcam 0</option>`;
  }
}

liveUi.source.addEventListener("change", () => {
  const value = liveUi.source.value;
  if (/URFD|(^|[\\/_])(fall|adl)-\d+/i.test(value)) liveUi.urfd.checked = true;
});

liveUi.start.addEventListener("click", async () => {
  liveUi.start.disabled = true;
  try {
    live.points = [];
    const session = await api("/v1/live/start", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        source: liveUi.source.value,
        camera_id: liveUi.camera.value.trim() || "CAM-LIVE",
        urfd_preview: liveUi.urfd.checked,
        loop: liveUi.loop.checked,
      }),
    });
    applySession(session);  // enable Stop right away instead of waiting for the socket
    liveUi.banner.classList.add("hidden");
  } catch (error) {
    liveUi.start.disabled = false;
    showToast(`Không thể bắt đầu: ${error.message}`);
  }
});

liveUi.stop.addEventListener("click", async () => {
  try { await api("/v1/live/stop", { method: "POST" }); } catch (error) { showToast(error.message); }
});
liveUi.ack.addEventListener("click", () => resolveAlert("acknowledged"));
liveUi.falseAlarm.addEventListener("click", () => resolveAlert("false_alarm"));
window.addEventListener("resize", drawChart);
window.setInterval(renderEscalations, 1000);

loadLiveSources();
connectLive();


/* ------------------------------------------------------------------------
   One-tap video call: start from the alert banner, follow call state, show the log.
------------------------------------------------------------------------ */
const callUi = {
  button: $("#callButton"), note: $("#alertCall"), panel: $("#callHistoryPanel"),
  rows: $("#callRows"), pill: $("#devicePill"),
};
const callState = { enabled: false };
const CALL_LABEL = {
  RINGING: ["Đang đổ chuông", ""], ACTIVE: ["Đang gọi", "ok"], ENDED: ["Đã kết thúc", "ok"],
  DECLINED: ["Bị từ chối", "bad"], MISSED: ["Không trả lời", "bad"], CANCELLED: ["Đã hủy", ""], FAILED: ["Gián đoạn", "bad"],
};

function callHeaders() {
  const key = sessionStorage.getItem("fg_api_key");
  return key ? { "X-API-Key": key } : {};
}

async function initCalls() {
  try {
    const response = await fetch("/v1/calls/status", { headers: callHeaders() });
    if (!response.ok) return;
    const status = await response.json();
    callState.enabled = true;
    callUi.button.classList.remove("hidden");
    callUi.panel.classList.remove("hidden");
    setDevices(status.devices_online);
    refreshCalls();
  } catch { /* calls are optional */ }
}

function setDevices(online) {
  callUi.pill.classList.toggle("online", online > 0);
  callUi.pill.classList.toggle("offline", online === 0);
  callUi.pill.querySelector("span").textContent = online > 0 ? `Thiết bị tại nhà: ${online} đang chờ` : "Thiết bị tại nhà: offline";
}

async function refreshCalls() {
  if (!callState.enabled) return;
  try {
    const history = await (await fetch("/v1/calls/history?limit=10", { headers: callHeaders() })).json();
    const items = history.items || [];
    callUi.rows.innerHTML = items.length ? items.map((call) => {
      const [label, tone] = CALL_LABEL[call.status] || [call.status, ""];
      const when = call.created_at ? new Date(call.created_at).toLocaleString("vi-VN") : "—";
      const duration = call.duration_seconds == null ? "—" : `${Math.round(call.duration_seconds)}s`;
      return `<tr><td>${escapeHtml(when)}</td><td><strong>${escapeHtml(call.event_id)}</strong></td>`
        + `<td><span class="badge ${tone}">${escapeHtml(label)}</span></td><td>${duration}</td>`
        + `<td>${call.media_connected ? "Có" : "—"}</td></tr>`;
    }).join("") : '<tr><td class="loading-row" colspan="5">Chưa có cuộc gọi nào.</td></tr>';
  } catch { /* keep the previous table */ }
}

function onCallMessage(call) {
  const [label] = CALL_LABEL[call.status] || [call.status];
  if (call.event_id === live.alertEventId) {
    callUi.note.classList.remove("hidden");
    callUi.note.textContent = `📹 ${label}${call.duration_seconds ? ` · ${Math.round(call.duration_seconds)}s` : ""}`;
  }
  if (["MISSED", "DECLINED"].includes(call.status)) showToast(`📵 Cuộc gọi video: ${label.toLowerCase()}. Cảnh báo vẫn đang chờ xác nhận.`);
  refreshCalls();
}

async function startCall() {
  if (!live.alertEventId) return;
  callUi.button.disabled = true;
  try {
    let response = await fetch("/v1/calls", {
      method: "POST", headers: { "Content-Type": "application/json", ...callHeaders() },
      body: JSON.stringify({ event_id: live.alertEventId }),
    });
    if (response.status === 403) {
      const key = window.prompt("Cần khóa API (FALLGUARD_API_KEY) để gọi video:");
      if (key) {
        sessionStorage.setItem("fg_api_key", key);
        response = await fetch("/v1/calls", {
          method: "POST", headers: { "Content-Type": "application/json", ...callHeaders() },
          body: JSON.stringify({ event_id: live.alertEventId }),
        });
      }
    }
    const body = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(body.detail || `HTTP ${response.status}`);
    window.open(body.caregiver_url, "_blank");
    showToast(body.device_online
      ? "📹 Đang gọi tới thiết bị tại nhà…"
      : "Thiết bị tại nhà đang offline — vẫn đổ chuông trong 45 giây, cảnh báo tiếp tục leo thang.");
  } catch (error) {
    showToast(`Không thể gọi video: ${error.message}`);
  } finally {
    callUi.button.disabled = false;
  }
}

callUi.button.addEventListener("click", startCall);
initCalls();
