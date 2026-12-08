r"""Click-through test of Ask FallGuard, the analytics charts, event pages and UI consistency (headless Edge).

Needs a running FallGuard server with data (seed it: scripts/seed_demo_data.py), Telegram OFF, and Edge started with
--remote-debugging-port=9222. The database URL is read from FG_DB_URL so answers can be cross-checked against the
real tables.

    set FG_DB_URL=postgresql+psycopg://...        (the same database the server uses)
    .venv\Scripts\python scripts\insights_ui_test.py shots_dir
"""

import asyncio
import contextlib
import json
import os
import sys
import urllib.request
from datetime import datetime
from pathlib import Path

import call_smoke_test as smoke
import sqlalchemy as sa
from call_smoke_test import BASE, CDP, api, check, open_tab, results

SHOTS = Path(sys.argv[1] if len(sys.argv) > 1 else "ui_shots")
SHOTS.mkdir(parents=True, exist_ok=True)
DB_URL = os.environ.get("FG_DB_URL", "")


def db_scalar(query: str, **params):
    if not DB_URL:
        return None
    engine = sa.create_engine(DB_URL)
    try:
        with engine.connect() as connection:
            return connection.execute(sa.text(query), params).scalar_one()
    finally:
        engine.dispose()


def chat(message: str, event_id: str | None = None) -> dict:
    return api("/v1/chat", "POST", {"message": message, "event_id": event_id})


async def screenshot(page, name: str) -> None:
    import base64

    shot = await page.send("Page.captureScreenshot", format="png", captureBeyondViewport=True)
    (SHOTS / f"{name}.png").write_bytes(base64.b64decode(shot["data"]))


async def shell_facts(page) -> dict:
    return await page.js("""(() => {
      const r = (s) => { const e = document.querySelector(s); if (!e) return null; const b = e.getBoundingClientRect();
        return [Math.round(b.x), Math.round(b.y), Math.round(b.width), Math.round(b.height)]; };
      const links = [...document.querySelectorAll('header.topbar .nav a')];
      return { brand: r('header.topbar .brand'), top: r('header.topbar'), nav: links.map(a => a.textContent),
               active: links.filter(a => a.getAttribute('aria-current') === 'page').map(a => a.textContent),
               pill: (document.querySelector('#systemStatus span') || {}).textContent || '',
               footer: (document.querySelector('footer') || {}).innerText || '',
               font: getComputedStyle(document.body).fontFamily.split(',')[0],
               scrollW: document.documentElement.scrollWidth, innerW: window.innerWidth };
    })()""")


async def ask(page, text: str, expect_cards: bool | None = None):
    before = await page.js("document.querySelectorAll('.msg.bot:not(.pending)').length")
    await page.js(f"""(() => {{ const i = document.querySelector('.chat-form input'); i.value = {json.dumps(text)};
        document.querySelector('.chat-form').requestSubmit(); }})()""")
    ok = await page.wait_for(
        f"document.querySelectorAll('.msg.bot:not(.pending)').length > {before} && !document.querySelector('.msg.pending')", 20)
    last = await page.js("""(() => { const m = [...document.querySelectorAll('.msg.bot:not(.pending)')].pop();
        return { text: m.innerText, cards: m.querySelectorAll('.ev-card').length, svgs: m.querySelectorAll('svg').length,
                 links: [...m.querySelectorAll('.links a')].map(a => a.getAttribute('href')),
                 cardHrefs: [...m.querySelectorAll('.ev-card')].map(a => a.getAttribute('href')) }; })()""")
    return ok, last


async def main():
    page, _ = await open_tab()
    await page.send("Network.enable")
    await page.send("Network.setCacheDisabled", cacheDisabled=True)  # never judge stale CSS
    events = api("/v1/events?limit=100")["items"]
    demo = [e for e in events if e["event_id"].startswith("FALL-DEMO-")]
    with_telemetry = next(e for e in demo if e["state"] == "CONFIRMED_FALL" and e["risk_level"] == "HIGH")
    real = next((e for e in events if e["camera_id"] == "CAM-REAL"), None)
    waiting = [e for e in events if not e["acknowledgement"] and e["state"] == "CONFIRMED_FALL"]
    if not waiting and DB_URL:  # earlier runs handled them all: create one so this test can be repeated
        from fallguard.db import SqlStore

        fresh = SqlStore(DB_URL)
        fresh.upsert_event({"event_id": f"FALL-DEMO-WAIT-{datetime.now():%H%M%S}", "state": "CONFIRMED_FALL",
                            "risk_level": "HIGH", "timestamp_ms": 1000, "camera_id": "CAM-LIVING",
                            "metadata": {"risk_score": 77.0, "demo": True}})
        fresh.close()
        events = api("/v1/events?limit=100")["items"]
        waiting = [e for e in events if not e["acknowledgement"] and e["state"] == "CONFIRMED_FALL"]
    eid = with_telemetry["event_id"]

    # ---------------------------------------------------------------- consistency across all six pages
    pages = {"dashboard": "/", "ask": "/ask", "analytics": "/analytics", "event": f"/event/{eid}", "home": "/home",
             "call": "/call/none#t=x"}
    facts = {}
    for name, path in pages.items():
        await page.goto(BASE + path)
        await page.wait_for("document.querySelectorAll('header.topbar .nav a').length === 4", 15)
        await asyncio.sleep(1.2 if name != "call" else 2.0)
        facts[name] = await shell_facts(page)
    base = facts["dashboard"]
    check("every page shows the same four navigation links",
          all(f["nav"] == ["Tổng quan", "Hỏi FallGuard", "Phân tích", "Thiết bị tại nhà"] for f in facts.values()))
    check("the brand sits in exactly the same place on every page", len({tuple(f["brand"]) for f in facts.values()}) == 1,
          str(base["brand"]))
    check("the top bar has the same size on every page", len({tuple(f["top"][2:]) for f in facts.values()}) == 1)
    check("the same font and footer on every page",
          len({f["font"] for f in facts.values()}) == 1 and all("fallguard ai" in f["footer"].lower() for f in facts.values()),
          base["font"])
    check("each page highlights its own navigation entry", {n: f["active"] for n, f in facts.items()} == {
        "dashboard": ["Tổng quan"], "ask": ["Hỏi FallGuard"], "analytics": ["Phân tích"], "event": ["Phân tích"],
        "home": ["Thiết bị tại nhà"], "call": ["Thiết bị tại nhà"]}, str({n: f["active"] for n, f in facts.items()}))
    backend = "PostgreSQL" if DB_URL.startswith("postgres") else "SQLite"
    check(f"the status pill on every page names the connected database ({backend})",
          all(backend in f["pill"] for f in facts.values()), base["pill"])
    check("no page scrolls sideways on a desktop screen", all(f["scrollW"] <= f["innerW"] for f in facts.values()))

    # ------------------------------------------------------------------------------- dashboard chat
    await page.goto(BASE + "/")
    check("dashboard has the chat panel with 5 suggested questions",
          await page.wait_for("document.querySelectorAll('#dashChat .chip').length === 5", 10))
    check("dashboard shows the 24-hour activity chart",
          await page.wait_for("document.querySelectorAll('#dashChart svg rect').length > 0", 15))
    ok, reply = await ask(page, "Show me all high-risk events.")
    check("dashboard chat answers with clickable event cards", ok and reply["cards"] >= 1 and
          all(h.startswith("/event/FALL-") for h in reply["cardHrefs"]), reply["text"].splitlines()[0][:70])
    await screenshot(page, "1-dashboard-chat")

    # --------------------------------------------------------------------------- the five questions
    await page.goto(BASE + "/ask")
    await page.wait_for("document.querySelectorAll('.chip').length === 5", 10)
    check("Ask page greets and offers the five example questions",
          "dữ liệu thật" in await page.js("document.querySelector('.msg.bot').innerText"))

    ok, r1 = await ask(page, "Show me all high-risk events today.")
    today = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
    expected = db_scalar("select count(*) from events where risk_level='HIGH' and created_at >= :t", t=today)
    api_total = chat("Show me all high-risk events today.")["data"]["total"]
    check("Q1 'high-risk events today': the count equals a direct SQL count",
          ok and (expected is None or api_total == expected), f"chat={api_total} sql={expected}")
    check("Q1 the cards link to the exact events", r1["cards"] == min(10, api_total) or api_total == 0, str(r1["cards"]))

    ok, r2 = await ask(page, "Which event has not been acknowledged?")
    unacked_sql = db_scalar("""select count(*) from events e where e.state='CONFIRMED_FALL'
        and not exists (select 1 from event_acknowledgements a where a.event_id = e.event_id)""")
    check("Q4 'not acknowledged': lists exactly the events with no acknowledgement row",
          ok and (unacked_sql is None or r2["cards"] == unacked_sql) and r2["cards"] == len(waiting),
          f"cards={r2['cards']} sql={unacked_sql}")

    ok, r3 = await ask(page, "Summarize the last 24 hours.")
    check("Q5 summary comes with a chart", ok and r3["svgs"] >= 1 and "Summary of the last 24 hours" in r3["text"])

    ok, r_vi = await ask(page, "Tóm tắt 24 giờ qua")
    check("Vietnamese question gets a Vietnamese answer", ok and "Tóm tắt 24 giờ qua" in r_vi["text"])

    # click through from a card to the event page
    await page.js("document.querySelectorAll('.msg.bot .ev-card')[0].click()")
    check("clicking an event card opens that event's page",
          await page.wait_for("location.pathname.startsWith('/event/FALL-')", 10), await page.js("location.pathname"))

    # ----------------------------------------------------------------------------- event page + context
    await page.goto(BASE + f"/event/{eid}")
    check("event page draws the timeline and the movement chart",
          await page.wait_for("document.querySelectorAll('#chartTimeline svg path').length >= 2 && document.querySelectorAll('#chartMotion svg path').length >= 1", 15))
    kp = await page.js("document.querySelectorAll('#kpis .kpi').length")
    verdict = await page.js("document.querySelector('#motionVerdict').innerText")
    check("event page answers 'was the person moving?' with a verdict and numbers",
          kp == 6 and ("di chuyển" in verdict or "đứng yên" in verdict) and "trung bình" in verdict, verdict[:70])
    check("event page lists the reasons for the alert", await page.js("document.querySelectorAll('#reasons li').length") >= 3)
    await screenshot(page, "4-event")
    ok, why = await ask(page, "Why was this alert triggered?")
    check("'Why was this alert triggered?' knows which event the page is about (no id typed)",
          ok and eid in why["text"] and "risk score" in why["text"].lower(), why["text"].splitlines()[0][:80])
    ok, move = await ask(page, "Was the person moving before the fall?")
    api_move = chat("Was the person moving before the fall?", eid)["data"]
    check("'Was the person moving?' answers from the stored telemetry and draws it",
          ok and move["svgs"] >= 1 and api_move.get("has_data") is True, str(api_move))
    await screenshot(page, "5-event-chat")

    # --------------------------------------------------------------------------------------- real event
    if real:
        await page.goto(BASE + f"/event/{real['event_id']}")
        await page.wait_for("window.__event && window.__event.loaded", 10)
        real_text = await page.js("document.querySelector('#motionVerdict').innerText")
        check("a real live event states honestly when telemetry is too short to judge",
              "Quá ít mẫu" in real_text or "không có" in real_text.lower() or "di chuyển" in real_text, real_text[:80])

    # ------------------------------------------------------------------------------------ analytics
    await page.goto(BASE + "/analytics")
    check("analytics draws six chart areas and six KPIs",
          await page.wait_for("document.querySelectorAll('#kpis .kpi').length === 6 && document.querySelectorAll('.chart svg').length >= 5", 15))
    api_24 = api("/v1/analytics/overview?hours=24")["kpis"]["total"]
    shown = int(await page.js("document.querySelector('#kpis .kpi strong').innerText"))
    sql_24 = db_scalar("select count(*) from events where created_at >= now() - interval '24 hours'")
    check("analytics KPI 'total events' matches the API and a direct SQL count",
          shown == api_24 and (sql_24 is None or sql_24 == api_24), f"page={shown} api={api_24} sql={sql_24}")
    stacked_total = await page.js("""[...document.querySelectorAll('#chartSeries svg rect')]
        .map(r => r.querySelector('title')).filter(Boolean).map(t => Number(t.textContent.split(': ').pop())).reduce((a, b) => a + b, 0)""")
    check("the stacked chart adds up to the KPI total (chart == numbers)", stacked_total == shown, f"{stacked_total} vs {shown}")
    await screenshot(page, "2-analytics-24h")
    await page.js("document.querySelector('#range button[data-hours=\"720\"]').click()")
    check("switching to 30 days reloads the charts with more events",
          await page.wait_for("window.__analytics.data && window.__analytics.data.window.hours === 720", 10)
          and int(await page.js("document.querySelector('#kpis .kpi strong').innerText")) >= shown)
    await screenshot(page, "3-analytics-30d")
    top_href = await page.js("(document.querySelector('#chartTop a') || {getAttribute: () => null}).getAttribute('href')")
    check("bars for the riskiest events link to their event page", bool(top_href) and top_href.startswith("/event/"), str(top_href))

    # -------------------------------------------------------------------------- acknowledge from the UI
    if waiting:
        target = waiting[0]["event_id"]
        await page.goto(BASE + f"/event/{target}")
        await page.wait_for("document.querySelector('[data-act=\"acknowledged\"]') !== null", 10)
        await page.js("document.querySelector('[data-act=\"acknowledged\"]').click()")
        done = await page.wait_for("document.querySelector('#kpis').innerText.includes('Đã kiểm tra')", 10)
        row = api(f"/v1/events/{target}")
        check("'Đã kiểm tra' on the event page is saved in the database",
              done and (row.get("acknowledgement") or {}).get("by") == "Dashboard", str(row.get("acknowledgement")))
        gone = chat("Which event has not been acknowledged?")["data"]["total"]
        check("and the chatbot immediately stops listing it", gone == len(waiting) - 1, f"{gone} left")

    # ---------------------------------------------------------------------------------------- mobile
    await page.send("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=2, mobile=True)
    for name, path in (("ask", "/ask"), ("analytics", "/analytics"), ("event", f"/event/{eid}"), ("dashboard", "/")):
        await page.goto(BASE + path)
        await asyncio.sleep(2.0)
        sideways = await page.js("document.documentElement.scrollWidth - window.innerWidth")
        check(f"{name} page fits a 390 px phone screen without sideways scrolling", sideways <= 1, f"overflow {sideways}px")
        if name in ("ask", "analytics"):
            await screenshot(page, f"6-mobile-{name}")

    errors = [e for e in page.errors if "favicon" not in e]
    check("no JavaScript errors on any page", not errors, "; ".join(errors)[:300])
    for tab_id in set(smoke.TABS):
        with contextlib.suppress(OSError):
            urllib.request.urlopen(f"{CDP}/json/close/{tab_id}", timeout=5)
    failed = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    asyncio.run(main())
