/* Event detail page: GET /v1/events/{id}/timeline + acknowledgement actions + contextual chat. */
const $ = (selector) => document.querySelector(selector);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#039;" }[c]));
const eventId = decodeURIComponent(location.pathname.split("/").filter(Boolean).pop() || "");
window.__event = { loaded: false };

const fmtTime = (iso) => (iso ? new Date(iso).toLocaleString("vi-VN") : "—");
const secs = (v) => (v == null ? "—" : `${Number(v).toFixed(1)} s`);
const LEVEL_CLASS = { HIGH: "high", MEDIUM: "medium" };
const ACK_VI = { acknowledged: "Đã kiểm tra", false_alarm: "Cảnh báo giả", recovered: "Tự đứng dậy" };
const CALL_VI = { ENDED: "Đã kết thúc", MISSED: "Nhỡ", DECLINED: "Bị từ chối", CANCELLED: "Đã hủy", FAILED: "Gián đoạn", ACTIVE: "Đang gọi", RINGING: "Đang đổ chuông" };
const ACTIVITY_VI = { STANDING: "đứng", WALKING: "đi bộ", SITTING: "ngồi", BENDING: "cúi người", FALLING: "đang ngã", LYING_STILL: "nằm bất động" };

function renderMotion(movement) {
  const box = $("#motionVerdict");
  if (!movement.has_data) {
    FGCharts.empty($("#chartMotion"), "Không có dữ liệu chuyển động");
    box.textContent = movement.reason === "too_few_motion_samples"
      ? "Quá ít mẫu khung xương trong 10 giây trước khi ngã nên chưa thể kết luận."
      : "Không có telemetry chuyển động cho sự kiện này (sự kiện có trước khi hệ thống ghi telemetry, hoặc nguồn không có dữ liệu khung xương).";
    return;
  }
  FGCharts.line($("#chartMotion"), [{ name: "Chuyển động", cls: "line-b", area: false,
    points: movement.series.map((s) => ({ x: s.rel_s, y: s.motion })) }], {
    height: 170, xlabel: "giây so với lúc ngã bắt đầu", yFormat: (v) => v.toFixed(3),
    thresholds: [{ y: movement.still_threshold, label: "đứng yên" }, { y: movement.active_threshold, label: "hoạt động" }],
  });
  const verdict = { active: ["Có, người đó đang di chuyển.", "active"], light: ["Chỉ di chuyển nhẹ.", "active"], still: ["Không, người đó gần như đứng yên.", "still"] }[movement.level];
  box.className = `verdict-box ${verdict[1]}`;
  box.innerHTML = `<strong>${verdict[0]}</strong> Chuyển động trung bình <b>${movement.mean_motion.toFixed(3)}</b> mỗi bước,
    ${Math.round(movement.moving_fraction * 100)}% số mẫu vượt ngưỡng đứng yên (${movement.still_threshold}).
    ${movement.dominant_activity ? `Hoạt động nhận diện chủ yếu: <b>${esc(ACTIVITY_VI[movement.dominant_activity] || movement.dominant_activity)}</b>.` : ""}`;
}

function renderTimeline(data) {
  const confirmed = data.confirmed_ms;
  const points = (key, scale) => data.samples.map((s) => ({ x: (s.t_ms - confirmed) / 1000, y: s[key] == null ? null : s[key] * scale }));
  const markers = [{ x: 0, label: "Xác nhận ngã" }];
  if (data.movement.onset_ms != null) markers.unshift({ x: (data.movement.onset_ms - confirmed) / 1000, label: "Bắt đầu ngã" });
  FGCharts.line($("#chartTimeline"), [
    { name: "Xác suất ngã (%)", cls: "line-a", area: true, points: points("smoothed_probability", 100) },
    { name: "Điểm rủi ro", cls: "line-b", points: points("risk_score", 1) },
  ], { height: 210, yMax: 100, yFormat: (v) => `${Math.round(v)}`, xlabel: "giây", markers,
       emptyText: "Chưa có telemetry cho sự kiện này" });
}

function render(data) {
  const e = data.event, x = data.explain, meta = e.metadata || {};
  $("#eventTitle").textContent = e.event_id;
  $("#eventLede").innerHTML = `<span class="badge ${LEVEL_CLASS[e.risk_level] || ""}">${esc(e.risk_level)}</span>
    &nbsp;${esc(e.state)} · ${esc(e.camera_id || "—")} · ${fmtTime(e.created_at)}`;
  document.title = `FallGuard AI · ${e.event_id}`;

  const ack = e.acknowledgement;
  const tiles = [
    ["Điểm rủi ro", e.risk_score == null ? "—" : Math.round(e.risk_score), x.risk_band || e.risk_level, e.risk_level === "HIGH" ? "high" : ""],
    ["Xác suất ngã", `${Math.round((e.fall_probability || 0) * 100)}%`, `đỉnh ${Math.round((x.peak_probability || e.fall_probability || 0) * 100)}%`, ""],
    ["Trạng thái", e.state === "CONFIRMED_FALL" ? "Đã xác nhận" : e.state === "RECOVERED" ? "Tự hồi phục" : e.state, e.self_recovery ? "người đã đứng dậy" : "", ""],
    ["Bất động", secs(e.inactive_seconds), `nằm ${secs(x.lying_seconds)}`, ""],
    ["Xử lý", ack ? (ACK_VI[ack.status] || ack.status) : "Chưa ai", ack ? `${ack.by || "—"} · ${fmtTime(ack.at)}` : "đang chờ xác nhận", ack ? "ok" : "warn"],
    ["Nhắc lại", e.escalation_level || 0, "lần leo thang", ""],
  ];
  $("#kpis").innerHTML = tiles.map(([l, v, h, t]) => `<div class="kpi ${t}"><small>${esc(l)}</small><strong class="${String(v).length > 7 ? "sm" : ""}">${esc(v)}</strong><em>${esc(h)}</em></div>`).join("");

  const actions = $("#actions");
  actions.innerHTML = `<a class="secondary-button" href="/ask?event=${encodeURIComponent(e.event_id)}" style="text-decoration:none">💬 Hỏi về sự kiện này</a>`;
  if (!ack) {
    actions.insertAdjacentHTML("beforeend", `<button class="secondary-button" data-act="acknowledged">✅ Đã kiểm tra</button>
      <button class="ghost-button" data-act="false_alarm">❌ Cảnh báo giả</button>`);
    actions.querySelectorAll("[data-act]").forEach((button) => button.addEventListener("click", async () => {
      button.disabled = true;
      await fetch(`/v1/events/${encodeURIComponent(e.event_id)}/acknowledge`, { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ resolution: button.dataset.act, by: "Dashboard" }) });
      load();
    }));
  }

  renderTimeline(data);
  renderMotion(data.movement);

  const reasons = x.explanation.length ? x.explanation : [];
  $("#reasonSub").textContent = reasons.length ? "Các bằng chứng cộng lại thành điểm rủi ro." : "Sự kiện này được lưu trước khi hệ thống ghi lý do chi tiết.";
  $("#reasons").innerHTML = (reasons.length ? reasons : x.evidence).map((line, index) => {
    const m = line.match(/\(([+-]\d+) điểm\)/);
    const body = esc(line.replace(/\s*\([+-]\d+ điểm\)/, ""));
    return `<li><span>${index === 0 && reasons.length ? `<strong>${body}</strong>` : body}</span>${m ? `<span class="pts ${m[1].startsWith("-") ? "neg" : "pos"}">${m[1]}</span>` : ""}</li>`;
  }).join("") || "<li><span>Không có dữ liệu</span></li>";
  if (x.factors.length) {
    FGCharts.bars($("#chartFactors"), x.factors.map((f) => ({ label: FGCharts.factorName(f.key), value: f.points, tooltip: f.label })), { height: 150, signed: true, label: "Yếu tố rủi ro" });
  }

  const rows = [["Camera", e.camera_id], ["Người", e.person_id], ["Nguồn", e.source], ["Tư thế", x.posture], ["Hoạt động", ACTIVITY_VI[x.activity] || x.activity],
    ["Chất lượng pose", x.pose_quality == null ? null : `${Math.round(x.pose_quality * 100)}%`], ["Phát hiện lúc", fmtTime(e.created_at)], ["Cập nhật", fmtTime(e.updated_at)]];
  $("#meta").innerHTML = rows.filter(([, v]) => v != null && v !== "").map(([k, v]) => `<div><dt>${esc(k)}</dt><dd>${esc(v)}</dd></div>`).join("");

  if (e.snapshot_path && /snapshots[\\/]/.test(e.snapshot_path)) {
    $("#snapshot").src = `/artifacts/snapshots/${encodeURIComponent(e.snapshot_path.split(/[\\/]/).pop())}`;
    $("#snapshotCard").hidden = false;
  }
  $("#callsCard").hidden = !data.calls.length;
  $("#calls").innerHTML = data.calls.map((c) => `<li><span>${fmtTime(c.created_at)}</span><span class="pts">${esc(CALL_VI[c.status] || c.status)}${c.duration_seconds ? ` · ${Math.round(c.duration_seconds)}s` : ""}</span></li>`).join("");
}

let chat = null;
async function load() {
  try {
    const response = await fetch(`/v1/events/${encodeURIComponent(eventId)}/timeline`);
    if (response.status === 404) {
      $("#eventTitle").textContent = "Không tìm thấy sự kiện";
      $("#eventLede").textContent = eventId;
      return;
    }
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const data = await response.json();
    render(data);
    window.__event = { loaded: true, data };
  } catch (error) {
    $("#eventTitle").textContent = "Không tải được sự kiện";
  }
  if (!chat) chat = FGChat.mount($("#chat"), { eventId });
}
load();
