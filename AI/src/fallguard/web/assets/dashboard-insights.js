/* Dashboard additions: the "Ask FallGuard" chat panel and a 24-hour activity chart. */
(() => {
  const root = document.querySelector("#dashChat");
  if (!root || !window.FGChat) return;
  window.__chat = FGChat.mount(root, {});

  const summary = document.querySelector("#dashSummary");
  fetch("/v1/analytics/overview?hours=24").then((r) => r.json()).then((data) => {
    const k = data.kpis;
    FGCharts.stacked(document.querySelector("#dashChart"), data.series, { height: 150, label: "Sự kiện 24 giờ qua" });
    summary.innerHTML = k.total
      ? `<b>${k.total}</b> sự kiện, <b>${k.high_risk}</b> nguy cơ cao, <b>${k.unacknowledged}</b> chưa xác nhận.`
      : "Không có sự kiện nào trong 24 giờ qua.";
    window.__dashInsights = { loaded: true, data };
  }).catch(() => { summary.textContent = "Không tải được số liệu."; });
})();
