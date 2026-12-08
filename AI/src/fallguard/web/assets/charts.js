/* Tiny dependency-free SVG charts: bars, stacked bars, lines and donuts.
   Charts are drawn at the container's real pixel width (so text stays readable in narrow cards), redrawn when it
   resizes, use "nice" round axis ticks (integers for counts) and carry tooltips (<title>). */
(() => {
  const NS = "http://www.w3.org/2000/svg";
  const el = (tag, attrs = {}, children = []) => {
    const node = document.createElementNS(NS, tag);
    Object.entries(attrs).forEach(([key, value]) => { if (value != null) node.setAttribute(key, value); });
    [].concat(children).forEach((child) => child && node.append(child));
    return node;
  };
  const text = (value, attrs) => { const t = el("text", attrs); t.textContent = value; return t; };
  const title = (value) => { const t = el("title"); t.textContent = value; return t; };
  const levelClass = (level) => `bar-${String(level || "low").toLowerCase()}`;
  const FACTOR_NAME = {
    fall_probability: "Xác suất ngã", lying: "Nằm", inactivity: "Bất động", activity: "Hoạt động",
    recovery: "Tự hồi phục", pose_quality: "Chất lượng pose",
  };

  /* Round axis ticks: a 1/2/5 x 10^n step; integer steps when the data are counts. */
  function niceTicks(lo, hi, target = 4, integer = false) {
    if (hi <= lo) hi = lo + 1;
    let step = (hi - lo) / target;
    const power = 10 ** Math.floor(Math.log10(step));
    step = [1, 2, 5, 10].map((m) => m * power).find((s) => s >= step) || 10 * power;
    if (integer) step = Math.max(1, Math.ceil(step));
    const start = Math.floor(lo / step) * step;
    const end = Math.ceil(hi / step) * step;
    const ticks = [];
    for (let v = start; v <= end + step / 2; v += step) ticks.push(Number(v.toFixed(10)));
    return { ticks, min: start, max: end, step };
  }
  const fmt = (v, step = 1) => (Number.isInteger(v) ? String(v) : v.toFixed(step < 0.01 ? 3 : step < 0.1 ? 2 : 1));

  /* Draw at the container width and redraw when the width changes. */
  function responsive(container, draw) {
    container.classList.add("chart");
    container.__draw = draw;
    const width = () => Math.max(260, Math.floor(container.getBoundingClientRect().width || 600));
    container.__w = width();
    draw(container.__w);
    if (!container.__observer && "ResizeObserver" in window) {
      container.__observer = new ResizeObserver(() => {
        const w = width();
        if (Math.abs(w - container.__w) > 24) { container.__w = w; container.__draw(w); }
      });
      container.__observer.observe(container);
    }
  }
  function mount(container, svg) { container.replaceChildren(svg); }
  function empty(container, message = "Chưa có dữ liệu") {
    container.classList.add("chart");
    container.__draw = null;
    const box = document.createElement("div");
    box.className = "chart-empty";
    box.textContent = message;
    container.replaceChildren(box);
  }
  function legend(container, entries) {
    const box = document.createElement("div");
    box.className = "legend";
    box.innerHTML = entries.map((entry) => `<span><i style="background:${entry.color}"></i>${entry.label}</span>`).join("");
    container.append(box);
  }
  function gridY(svg, ticks, y, W, pad, format) {
    ticks.forEach((v) => svg.append(
      el("line", { class: "grid-line", x1: pad.l, x2: W - pad.r, y1: y(v), y2: y(v) }),
      text(format(v), { x: pad.l - 6, y: y(v) + 3, "text-anchor": "end" })));
  }

  /* Vertical bars. items: [{label, value, level?, href?, tooltip?}]  opts: {height, signed, unit, emptyText} */
  function bars(container, items, opts = {}) {
    if (!items || !items.length) return empty(container, opts.emptyText);
    responsive(container, (W) => {
      const H = opts.height || 190, pad = { l: 34, r: 8, t: 16, b: 34 };
      const values = items.map((item) => Number(item.value) || 0);
      const integer = values.every(Number.isInteger);
      const axis = niceTicks(opts.signed ? Math.min(...values, 0) : 0, Math.max(...values, 1), 4, integer);
      const y = (v) => pad.t + (1 - (v - axis.min) / (axis.max - axis.min)) * (H - pad.t - pad.b);
      const slot = (W - pad.l - pad.r) / items.length, barW = Math.min(46, slot * 0.66);
      const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": opts.label || "bar chart" });
      gridY(svg, axis.ticks, y, W, pad, (v) => fmt(v, axis.step));
      if (opts.signed) svg.append(el("line", { class: "axis", x1: pad.l, x2: W - pad.r, y1: y(0), y2: y(0) }));
      const maxChars = Math.max(4, Math.floor(slot / 6.2));
      const every = Math.max(1, Math.ceil(items.length / Math.max(2, Math.floor((W - pad.l) / 58))));
      items.forEach((item, index) => {
        const value = values[index];
        const x = pad.l + slot * index + (slot - barW) / 2;
        const top = Math.min(y(value), y(0)), height = Math.max(1.5, Math.abs(y(value) - y(0)));
        const cls = opts.signed ? (value >= 0 ? "bar-pos" : "bar-neg") : levelClass(item.level);
        const rect = el("rect", { class: cls, x, y: top, width: barW, height, rx: 3 },
          [title(item.tooltip || `${item.label}: ${fmt(value)}${opts.unit || ""}`)]);
        svg.append(item.href ? el("a", { href: item.href }, [rect]) : rect);
        if (index % every === 0) {
          const label = String(item.label);
          svg.append(text(label.length > maxChars ? `${label.slice(0, maxChars - 1)}…` : label,
            { x: x + barW / 2, y: H - 14, "text-anchor": "middle" }));
        }
        if (items.length <= 12 && slot > 26) svg.append(text(fmt(value, axis.step), { class: "value-label", x: x + barW / 2, y: top - 4, "text-anchor": "middle" }));
      });
      mount(container, svg);
    });
  }

  /* Stacked columns. items: [{label, HIGH, MEDIUM, LOW}] */
  function stacked(container, items, opts = {}) {
    const totals = (items || []).map((item) => item.HIGH + item.MEDIUM + item.LOW);
    if (!items || !items.length || !totals.some(Boolean)) return empty(container, opts.emptyText || "Không có sự kiện trong khoảng này");
    responsive(container, (W) => {
      const H = opts.height || 190, pad = { l: 30, r: 8, t: 12, b: 30 };
      const axis = niceTicks(0, Math.max(...totals), 4, true);
      const y = (v) => pad.t + (1 - v / axis.max) * (H - pad.t - pad.b);
      const slot = (W - pad.l - pad.r) / items.length, barW = Math.min(26, slot * 0.72);
      const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": opts.label || "events over time" });
      gridY(svg, axis.ticks, y, W, pad, (v) => String(v));
      const every = Math.max(1, Math.ceil(items.length / Math.max(2, Math.floor((W - pad.l) / 52))));
      items.forEach((item, index) => {
        const x = pad.l + slot * index + (slot - barW) / 2;
        let base = 0;
        ["LOW", "MEDIUM", "HIGH"].forEach((level) => {
          if (!item[level]) return;
          const top = y(base + item[level]);
          svg.append(el("rect", { class: levelClass(level), x, y: top, width: barW, height: y(base) - top, rx: 2 },
            [title(`${item.label} · ${level}: ${item[level]}`)]));
          base += item[level];
        });
        if (index % every === 0) svg.append(text(item.label, { x: x + barW / 2, y: H - 10, "text-anchor": "middle" }));
      });
      mount(container, svg);
      legend(container, [{ label: "Cao", color: "var(--coral)" }, { label: "Trung bình", color: "var(--amber)" }, { label: "Thấp", color: "var(--mint)" }]);
    });
  }

  /* Lines. series: [{name, cls, points:[{x,y}], area?}]
     opts: {height, yMax, thresholds, markers, xlabel, yFormat, emptyText} */
  function line(container, series, opts = {}) {
    const all = (series || []).flatMap((s) => s.points.filter((p) => p.y != null));
    if (!all.length) return empty(container, opts.emptyText);
    responsive(container, (W) => {
      const H = opts.height || 190, pad = { l: 40, r: 10, t: 16, b: 32 };
      const xs = all.map((p) => p.x);
      const x0 = Math.min(...xs), x1 = Math.max(...xs, x0 + 1e-9);
      const xAxis = niceTicks(x0, x1, 5);
      xAxis.ticks = xAxis.ticks.filter((v) => v >= x0 - 1e-9 && v <= x1 + 1e-9);  // ticks stay inside the data
      const top = opts.yMax != null ? opts.yMax : Math.max(...all.map((p) => p.y), ...(opts.thresholds || []).map((t) => t.y), 1e-9) * 1.08;
      const yAxis = opts.yMax != null ? { ticks: [0, 25, 50, 75, 100].map((v) => (v / 100) * opts.yMax), min: 0, max: opts.yMax, step: opts.yMax / 4 } : niceTicks(0, top, 4);
      const X = (v) => pad.l + ((v - x0) / (x1 - x0)) * (W - pad.l - pad.r);
      const Y = (v) => pad.t + (1 - (v - yAxis.min) / (yAxis.max - yAxis.min)) * (H - pad.t - pad.b);
      const yFormat = opts.yFormat || ((v) => fmt(v, yAxis.step));
      const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": opts.label || "line chart" });
      gridY(svg, yAxis.ticks, Y, W, pad, yFormat);
      xAxis.ticks.forEach((v) => svg.append(text(fmt(v, xAxis.step), { x: X(v), y: H - 12, "text-anchor": "middle" })));
      if (opts.xlabel) svg.append(text(opts.xlabel, { x: W - pad.r, y: H - 1, "text-anchor": "end" }));
      (opts.thresholds || []).forEach((t) => svg.append(
        el("line", { class: "threshold", x1: pad.l, x2: W - pad.r, y1: Y(t.y), y2: Y(t.y) }, [title(`${t.label}: ${t.y}`)]),
        text(t.label, { x: W - pad.r, y: Y(t.y) - 3, "text-anchor": "end" })));
      (opts.markers || []).forEach((m, index) => {
        if (m.x < x0 || m.x > x1) return;
        const anchorEnd = X(m.x) > W - 110;  // keep the label inside the chart and apart from its neighbour
        svg.append(el("line", { class: "marker", x1: X(m.x), x2: X(m.x), y1: pad.t, y2: H - pad.b }, [title(m.label)]),
          text(m.label, { class: "marker-label", x: X(m.x) + (anchorEnd ? -4 : 4), y: pad.t + 9 + index * 12, "text-anchor": anchorEnd ? "end" : "start" }));
      });
      series.forEach((s) => {
        const pts = s.points.filter((p) => p.y != null);
        if (!pts.length) return;
        const d = pts.map((p, i) => `${i ? "L" : "M"}${X(p.x).toFixed(1)},${Y(p.y).toFixed(1)}`).join(" ");
        if (s.area) svg.append(el("path", { class: "area-a", d: `${d} L${X(pts.at(-1).x)},${Y(yAxis.min)} L${X(pts[0].x)},${Y(yAxis.min)}Z` }));
        svg.append(el("path", { class: s.cls || "line-a", d, fill: "none", "stroke-width": 2, "stroke-linejoin": "round", "stroke-linecap": "round" }, [title(s.name || "")]));
      });
      mount(container, svg);
      if (series.length > 1 || series[0]?.name) {
        const colors = { "line-a": "var(--mint)", "line-b": "var(--amber)", "line-c": "var(--blue)" };
        legend(container, series.map((s) => ({ label: s.name, color: colors[s.cls || "line-a"] })));
      }
    });
  }

  /* Donut. parts: [{label, value, color}] */
  function donut(container, parts, opts = {}) {
    const total = (parts || []).reduce((sum, part) => sum + part.value, 0);
    if (!total) return empty(container, opts.emptyText);
    container.classList.add("chart");
    const S = 150, R = 58, r = 38, c = S / 2;
    const svg = el("svg", { viewBox: `0 0 ${S} ${S}`, role: "img", "aria-label": opts.label || "distribution" });
    const live = parts.filter((part) => part.value > 0);
    let angle = -Math.PI / 2;
    live.forEach((part) => {
      const tip = title(`${part.label}: ${part.value} (${Math.round((part.value / total) * 100)}%)`);
      if (live.length === 1) {  // a single slice is a full ring (an arc from a point to itself draws nothing)
        svg.append(el("circle", { cx: c, cy: c, r: (R + r) / 2, fill: "none", stroke: part.color, "stroke-width": R - r }, [tip]));
        return;
      }
      const sweep = (part.value / total) * Math.PI * 2;
      const end = angle + sweep;
      const p = (a, rad) => `${(c + rad * Math.cos(a)).toFixed(2)},${(c + rad * Math.sin(a)).toFixed(2)}`;
      const large = sweep > Math.PI ? 1 : 0;
      svg.append(el("path", { d: `M${p(angle, R)} A${R},${R} 0 ${large} 1 ${p(end, R)} L${p(end, r)} A${r},${r} 0 ${large} 0 ${p(angle, r)}Z`, fill: part.color }, [tip]));
      angle = end;
    });
    svg.append(text(String(total), { class: "donut-center", x: c, y: c + 7, "text-anchor": "middle" }));
    mount(container, svg);
    return total;
  }

  window.FGCharts = { bars, stacked, line, donut, legend, empty, niceTicks, factorName: (key) => FACTOR_NAME[key] || key };
})();
