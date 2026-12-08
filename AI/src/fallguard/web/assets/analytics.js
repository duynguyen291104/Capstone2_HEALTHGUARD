/* Analytics page: every number and chart comes from GET /v1/analytics/overview. */
const $ = (selector) => document.querySelector(selector);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#039;" }[c]));
const state = { hours: Number(new URLSearchParams(location.search).get("hours")) || 24 };
window.__analytics = { loaded: false, data: null };

const duration = (seconds) => {
  if (seconds == null) return "—";
  if (seconds < 60) return `${Math.round(seconds)} giây`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)} phút ${Math.round(seconds % 60)} giây`;
  return `${Math.floor(seconds / 3600)} giờ ${Math.round((seconds % 3600) / 60)} phút`;
};
const durationShort = (seconds) => {
  if (seconds == null) return "—";
  if (seconds < 60) return `${Math.round(seconds)} giây`;
  if (seconds < 3600) return `${Math.round(seconds / 60)} phút`;
  return `${(seconds / 3600).toFixed(1)} giờ`;
};
const LABEL = { HIGH: "Cao", MEDIUM: "Trung bình", LOW: "Thấp", true_fall: "Ngã thật", false_alarm: "Cảnh báo giả", uncertain: "Chưa chắc" };
const COLOR = { HIGH: "var(--coral)", MEDIUM: "var(--amber)", LOW: "var(--mint)", true_fall: "var(--mint)", false_alarm: "var(--coral)", uncertain: "var(--amber)" };
const CALL_LABEL = { ENDED: "Đã kết thúc", MISSED: "Nhỡ", DECLINED: "Từ chối", CANCELLED: "Đã hủy", FAILED: "Gián đoạn", ACTIVE: "Đang gọi", RINGING: "Đang đổ chuông" };
const CALL_LEVEL = { ENDED: "LOW", MISSED: "HIGH", DECLINED: "HIGH", FAILED: "HIGH", CANCELLED: "MEDIUM", ACTIVE: "LOW", RINGING: "MEDIUM" };

function legendFor(target, entries) {
  target.innerHTML = entries.map((e) => `<span><i style="background:${e.color}"></i>${esc(e.label)} · <b>${e.value}</b></span>`).join("");
}

function render(data) {
  const k = data.kpis;
  const tiles = [
    ["Tổng sự kiện", k.total, `${data.window.hours} giờ qua`, ""],
    ["Nguy cơ cao", k.high_risk, "mức HIGH", k.high_risk ? "high" : "ok"],
    ["Chưa xác nhận", k.unacknowledged, "đang chờ người xử lý", k.unacknowledged ? "warn" : "ok"],
    ["Cảnh báo giả", k.false_alarms, `${k.true_falls} ngã thật`, ""],
    ["Phản hồi TB", durationShort(k.avg_response_seconds), `chính xác ${duration(k.avg_response_seconds)} · trung vị ${durationShort(k.median_response_seconds)}`, ""],
    ["Điểm rủi ro TB", k.avg_risk_score ?? "—", "trên 100", ""],
  ];
  $("#kpis").innerHTML = tiles.map(([label, value, hint, tone]) =>
    `<div class="kpi ${tone}"><small>${esc(label)}</small><strong class="${String(value).length > 7 ? "sm" : ""}">${esc(value)}</strong><em>${esc(hint)}</em></div>`).join("");

  $("#seriesTitle").textContent = data.window.bucket === "day" ? "Sự kiện theo ngày" : "Sự kiện theo giờ";
  FGCharts.stacked($("#chartSeries"), data.series, { height: 200, label: "Sự kiện theo thời gian" });

  const risk = data.risk_distribution;
  const riskParts = ["HIGH", "MEDIUM", "LOW"].map((l) => ({ label: LABEL[l], value: risk[l], color: COLOR[l] }));
  FGCharts.donut($("#chartRisk"), riskParts, { emptyText: "Chưa có sự kiện" });
  legendFor($("#legendRisk"), riskParts);

  FGCharts.bars($("#chartResponse"), data.response_histogram.map((row, index, all) => ({
    label: row.label === "unanswered" ? "chưa xử lý" : row.label, value: row.count,
    level: row.label === "unanswered" ? "HIGH" : index >= all.length - 2 ? "MEDIUM" : "LOW",
  })), { height: 170, label: "Thời gian phản hồi" });

  const verdictParts = ["true_fall", "false_alarm", "uncertain"].map((l) => ({ label: LABEL[l], value: data.verdicts[l], color: COLOR[l] }));
  FGCharts.donut($("#chartVerdict"), verdictParts, { emptyText: "Chưa có phản hồi nào" });
  legendFor($("#legendVerdict"), verdictParts);

  const calls = Object.entries(data.calls).map(([status, count]) => ({ label: CALL_LABEL[status] || status, value: count, level: CALL_LEVEL[status] || "LOW" }));
  FGCharts.bars($("#chartCalls"), calls, { height: 170, emptyText: "Chưa có cuộc gọi nào", label: "Cuộc gọi video" });

  FGCharts.bars($("#chartTop"), data.top_events.map((event) => ({
    label: new Date(event.created_at).toLocaleString("vi-VN", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" }), value: event.risk_score, level: event.risk_level, href: `/event/${event.event_id}`,
    tooltip: `${event.event_id} · ${event.camera_id || "—"} · ${Math.round(event.risk_score)}/100`,
  })), { height: 190, emptyText: "Chưa có sự kiện có điểm rủi ro", label: "Sự kiện rủi ro cao nhất" });

  const notes = [];
  notes.push(k.total ? `Có <b>${k.total}</b> sự kiện trong ${data.window.hours} giờ qua, trong đó <b>${k.high_risk}</b> mức rủi ro cao.`
                     : "Không có sự kiện nào trong khoảng này. Mọi thứ yên ổn.");
  if (k.unacknowledged) notes.push(`<b>${k.unacknowledged}</b> sự kiện đang chờ xác nhận — mở <a class="text-link" href="/ask">Hỏi FallGuard</a> và hỏi “Sự kiện nào chưa được xác nhận?”.`);
  if (data.busiest_bucket) notes.push(`${data.window.bucket === "day" ? "Ngày" : "Giờ"} nhiều sự kiện nhất: <b>${esc(data.busiest_bucket.label)}</b> (${data.busiest_bucket.count} sự kiện).`);
  if (k.avg_response_seconds != null) notes.push(`Thời gian phản hồi trung bình <b>${duration(k.avg_response_seconds)}</b>, trung vị ${duration(k.median_response_seconds)}.`);
  if (k.false_alarms) notes.push(`<b>${k.false_alarms}</b> sự kiện bị người duyệt đánh dấu là cảnh báo giả.`);
  $("#insights").innerHTML = notes.map((n) => `<li><span>${n}</span></li>`).join("");
  $("#rangeText").textContent = `Số liệu tính trực tiếp từ cơ sở dữ liệu, ${data.window.hours} giờ gần nhất (theo ${data.window.bucket === "day" ? "ngày" : "giờ"}).`;
}

async function load() {
  document.querySelectorAll("#range button").forEach((b) => b.setAttribute("aria-pressed", String(Number(b.dataset.hours) === state.hours)));
  try {
    const response = await fetch(`/v1/analytics/overview?hours=${state.hours}`);
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const data = await response.json();
    window.__analytics = { loaded: true, data };
    render(data);
  } catch (error) {
    $("#kpis").innerHTML = `<div class="kpi high"><small>Lỗi</small><strong>!</strong><em>Không tải được số liệu</em></div>`;
  }
}

document.querySelectorAll("#range button").forEach((button) => button.addEventListener("click", () => {
  state.hours = Number(button.dataset.hours);
  history.replaceState(null, "", `?hours=${state.hours}`);
  load();
}));
load();
