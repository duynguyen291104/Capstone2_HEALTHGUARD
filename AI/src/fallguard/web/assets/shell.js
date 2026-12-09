/* Shared page shell: the same top bar, navigation, status pill and footer on every page. */
(() => {
  // Routing grants stay in the URL fragment/sessionStorage, never in HTTP URLs.
  const grant = new URLSearchParams(location.hash.slice(1)).get("healthguard");
  window.healthguardContext = grant || "";
  try {
    if (grant) sessionStorage.setItem("healthguard-context", grant);
    window.healthguardContext = grant || sessionStorage.getItem("healthguard-context") || "";
  } catch { /* The current launch link still works when browser storage is blocked. */ }
  if (grant) history.replaceState(null, "", location.pathname + location.search);
  const NAV = [
    ["/", "Tổng quan"],
    ["/ask", "Hỏi FallGuard"],
    ["/analytics", "Phân tích"],
    ["/home", "Thiết bị tại nhà"],
  ];
  const path = location.pathname.replace(/\/+$/, "") || "/";
  const isActive = (href) => {
    if (href === "/") return path === "/";
    if (href === "/analytics") return path === "/analytics" || path.startsWith("/event/");
    if (href === "/home") return path === "/home" || path.startsWith("/call/");
    return path === href;
  };

  const logo = `<span class="brand-mark"><svg viewBox="0 0 48 48" aria-hidden="true">
    <path d="M24 3 42 10v12c0 11.4-7.3 19.1-18 23C13.3 41.1 6 33.4 6 22V10L24 3Z"/>
    <path class="pulse" d="m12 25 7-1 3-8 5 15 3-7h7"/></svg></span>`;

  const top = document.querySelector("header.topbar") || document.body.insertAdjacentElement(
    "afterbegin", Object.assign(document.createElement("header"), { className: "topbar" }));
  top.innerHTML = `
    <a class="brand" href="/" aria-label="FallGuard AI">${logo}<span><strong>FallGuard</strong><small>AI Safety Console</small></span></a>
    <nav class="nav" aria-label="Điều hướng chính">
      ${NAV.map(([href, label]) => `<a href="${href}"${isActive(href) ? ' aria-current="page"' : ""}>${label}</a>`).join("")}
    </nav>
    <div class="system-pill" id="systemStatus"><i></i><span>Đang kết nối</span></div>`;

  fetch("/v1/integrations/healthguard/context", { headers: { "X-HealthGuard-Context": window.healthguardContext } })
    .then(async (response) => {
      const info = await response.json();
      if (!response.ok || info.integrated) {
        if (response.ok) {
          const person = document.querySelector("#personId");
          if (person) { person.value = info.elder_id || `group:${info.group_id}`; person.readOnly = true; }
        }
        const banner = document.createElement("p");
        banner.className = "notice";
        banner.textContent = response.ok
          ? `HealthGuard — ${info.elder_name || info.group_name}. Cảnh báo gửi về Telegram đã liên kết của chủ nhóm.`
          : "Hãy mở lại Giám sát té ngã từ HealthGuard để kết nối cảnh báo.";
        top.insertAdjacentElement("afterend", banner);
      }
    }).catch(() => {});

  let foot = document.querySelector("footer");
  if (!foot) foot = document.body.appendChild(document.createElement("footer"));
  foot.innerHTML = `<span>FallGuard AI · Capstone</span>
    <span class="shell-footer-links">${NAV.map(([href, label]) => `<a href="${href}">${label}</a>`).join("")}</span>`;

  const BACKEND = { sqlite: "SQLite", postgresql: "PostgreSQL" };
  fetch("/health").then((response) => response.json()).then((health) => {
    const pill = document.querySelector("#systemStatus");
    const ok = health.status === "ok";
    pill.classList.add(ok ? "online" : "offline");
    const backend = BACKEND[health.database_backend] || "";
    pill.querySelector("span").textContent =
      (ok ? "Hệ thống sẵn sàng" : "Hệ thống suy giảm") + (backend ? ` · ${backend}` : "");
  }).catch(() => {
    const pill = document.querySelector("#systemStatus");
    pill.classList.add("offline");
    pill.querySelector("span").textContent = "Mất kết nối";
  });
})();
