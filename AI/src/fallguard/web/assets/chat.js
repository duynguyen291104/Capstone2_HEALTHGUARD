/* Ask FallGuard chat component, used on the dashboard, /ask and every event page.
   Answers come from POST /v1/chat, which runs read-only queries on the real database. */
(() => {
  const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#039;" }[c]));

  const SUGGESTIONS = {
    vi: [
      "Cho tôi xem tất cả sự kiện nguy cơ cao hôm nay.",
      "Vì sao cảnh báo này được kích hoạt?",
      "Người đó có di chuyển trước khi ngã không?",
      "Sự kiện nào chưa được xác nhận?",
      "Tóm tắt 24 giờ qua.",
    ],
    en: [
      "Show me all high-risk events today.",
      "Why was this alert triggered?",
      "Was the person moving before the fall?",
      "Which event has not been acknowledged?",
      "Summarize the last 24 hours.",
    ],
  };
  const T = {
    vi: { ctx: "Đang hỏi về sự kiện", placeholder: "Hỏi về sự kiện, rủi ro, chuyển động trước khi ngã…", send: "Gửi", open: "Mở →",
      thinking: "Đang truy vấn cơ sở dữ liệu…", error: "Không kết nối được tới máy chủ. Hãy thử lại.",
      hello: "Xin chào! Tôi trả lời bằng **dữ liệu thật** trong cơ sở dữ liệu, kèm liên kết mở đúng sự kiện. Chọn một câu hỏi bên dưới hoặc tự gõ." },
    en: { ctx: "Asking about event", placeholder: "Ask about events, risk, movement before a fall…", send: "Send", open: "Open →",
      thinking: "Querying the database…", error: "Cannot reach the server. Please try again.",
      hello: "Hi! I answer from the **real data** in the database and link straight to the events. Pick a question below or type your own." },
  };

  function richText(value) {
    let html = "";
    let inList = false;
    String(value).split("\n").forEach((line) => {
      const item = line.match(/^- (.*)/);
      const body = esc(item ? item[1] : line).replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>");
      if (item) {
        if (!inList) { html += "<ul>"; inList = true; }
        html += `<li>${body}</li>`;
      } else {
        if (inList) { html += "</ul>"; inList = false; }
        if (body.trim()) html += `<p>${body}</p>`;
      }
    });
    return html + (inList ? "</ul>" : "");
  }

  function renderChart(box, chart) {
    const heading = document.createElement("h4");
    heading.textContent = chart.title || "";
    const target = document.createElement("div");
    box.append(heading, target);
    if (chart.type === "stacked") {
      FGCharts.stacked(target, chart.items, { height: 150 });
    } else if (chart.type === "line") {
      FGCharts.line(target, [{ name: "Motion", cls: "line-b", points: chart.points }],
        { height: 160, thresholds: chart.thresholds, xlabel: chart.xlabel, yFormat: (v) => v.toFixed(3) });
    } else {
      FGCharts.bars(target, chart.items.map((item) => ({ ...item, label: chart.signed ? FGCharts.factorName(item.label) : item.label, level: item.level || "LOW" })),
        { height: 160, signed: chart.signed });
    }
  }

  function mount(root, options = {}) {
    let lang = options.lang || "vi";
    let context = options.eventId || null;
    root.classList.add("chat");
    if (options.tall) root.classList.add("tall");
    root.innerHTML = `
      <div class="chat-ctx hidden"><span></span><b></b><button type="button" title="Bỏ ngữ cảnh" aria-label="Bỏ ngữ cảnh">×</button></div>
      <div class="chat-log" role="log" aria-live="polite"></div>
      <div class="chips"></div>
      <form class="chat-form">
        <input type="text" maxlength="500" autocomplete="off" aria-label="Câu hỏi">
        <button type="submit"></button>
      </form>`;
    const ui = {
      ctx: root.querySelector(".chat-ctx"), log: root.querySelector(".chat-log"), chips: root.querySelector(".chips"),
      form: root.querySelector(".chat-form"), input: root.querySelector("input"), send: root.querySelector(".chat-form button"),
    };

    const refreshStatic = () => {
      ui.input.placeholder = T[lang].placeholder;
      ui.send.textContent = T[lang].send;
      ui.ctx.querySelector("span").textContent = T[lang].ctx;
      ui.ctx.classList.toggle("hidden", !context);
      ui.ctx.querySelector("b").textContent = context || "";
    };
    const setChips = (items) => {
      ui.chips.innerHTML = "";
      items.forEach((question) => {
        const chip = document.createElement("button");
        chip.type = "button";
        chip.className = "chip";
        chip.textContent = question;
        chip.addEventListener("click", () => ask(question));
        ui.chips.append(chip);
      });
    };
    const scroll = () => { ui.log.scrollTop = ui.log.scrollHeight; };
    const bubble = (kind, html) => {
      const node = document.createElement("div");
      node.className = `msg ${kind}`;
      node.innerHTML = html;
      ui.log.append(node);
      scroll();
      return node;
    };

    function renderReply(reply) {
      lang = reply.language || lang;
      const node = bubble("bot", richText(reply.text));
      if (reply.events && reply.events.length) {
        const cards = document.createElement("div");
        cards.className = "cards";
        reply.events.forEach((event) => {
          const link = document.createElement("a");
          link.className = "ev-card";
          link.href = event.url;
          const level = String(event.risk_level || "").toLowerCase();
          link.innerHTML = `<div><span class="id">${esc(event.event_id)}</span>
            <small>${esc(event.time)} · ${esc(event.camera_id || "—")} · ${esc(event.acknowledged ? (event.ack_by || event.ack_status) : (event.waiting ? "⏳ " + event.waiting : "—"))}</small></div>
            <span class="badge ${level === "high" ? "high" : level === "medium" ? "medium" : ""}">${esc(event.risk_level)}${event.risk_score != null ? " · " + Math.round(event.risk_score) : ""}</span>
            <span class="go">${T[lang].open}</span>`;
          cards.append(link);
        });
        node.append(cards);
      }
      if (reply.chart) {
        const box = document.createElement("div");
        box.className = "chart-box";
        node.append(box);
        renderChart(box, reply.chart);
      }
      if (reply.links && reply.links.length) {
        const links = document.createElement("div");
        links.className = "links";
        reply.links.forEach((item) => {
          const a = document.createElement("a");
          a.href = item.url;
          a.textContent = item.label;
          links.append(a);
        });
        node.append(links);
      }
      if (reply.context_event_id) { context = reply.context_event_id; }
      refreshStatic();
      if (reply.suggestions && reply.suggestions.length) setChips(reply.suggestions);
      scroll();
    }

    async function ask(question) {
      const message = String(question || "").trim();
      if (!message) return;
      ui.input.value = "";
      bubble("user", `<p>${esc(message)}</p>`);
      const pending = bubble("bot pending", `<p>${esc(T[lang].thinking)}</p>`);
      ui.send.disabled = true;
      try {
        const response = await fetch("/v1/chat", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ message, event_id: context }),
        });
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        pending.remove();
        renderReply(await response.json());
      } catch (error) {
        pending.className = "msg bot";
        pending.innerHTML = `<p>${esc(T[lang].error)}</p>`;
      } finally {
        ui.send.disabled = false;
        ui.input.focus();
      }
    }

    ui.form.addEventListener("submit", (event) => { event.preventDefault(); ask(ui.input.value); });
    ui.ctx.querySelector("button").addEventListener("click", () => { context = null; refreshStatic(); });
    refreshStatic();
    bubble("bot", richText(T[lang].hello));
    setChips(SUGGESTIONS[lang]);
    return { ask, setContext: (id) => { context = id; refreshStatic(); } };
  }

  window.FGChat = { mount };
})();
