r"""Click-through smoke test of the live dashboard in headless Edge (DevTools Protocol).

It really clicks Start, Stop, "Da kiem tra" and "Canh bao gia", reloads the page with an
unanswered alert, and fails on any JavaScript console error. Run it only against a server
whose Telegram is OFF: it creates real confirmed-fall events that would page the chats
configured in .env.

    set FALLGUARD_TELEGRAM_ENABLED=false
    fallguard serve --config configs/risk_v1.yaml --checkpoint artifacts/urfd_activity_v1/best.pt --port 8010
    msedge --headless=new --remote-debugging-port=9222 --user-data-dir=<temp dir> about:blank
    .venv\Scripts\python scripts\ui_smoke_test.py screenshot.png

Use a throw-away runtime directory (paths.runtime_dir in the config): the test leaves
unacknowledged events behind.
"""
import asyncio
import base64
import json
import sys
import urllib.request
from pathlib import Path

import websockets

BASE = "http://127.0.0.1:8010"
CDP = "http://127.0.0.1:9222"
SHOT = sys.argv[1]
results = []


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""), flush=True)


def api(path, method="GET", body=None):
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json"},
        method=method,
    )
    return json.load(urllib.request.urlopen(req))


class Page:
    def __init__(self, ws):
        self.ws, self.n, self.errors = ws, 0, []
        self.pending = {}
        asyncio.ensure_future(self._reader())

    async def _reader(self):
        async for raw in self.ws:
            msg = json.loads(raw)
            if "id" in msg and msg["id"] in self.pending:
                self.pending[msg["id"]].set_result(msg)
            elif msg.get("method") == "Runtime.exceptionThrown":
                self.errors.append(msg["params"]["exceptionDetails"].get("exception", {}).get("description", "exception"))
            elif msg.get("method") == "Runtime.consoleAPICalled" and msg["params"]["type"] == "error":
                self.errors.append(" ".join(str(a.get("value", a.get("description", ""))) for a in msg["params"]["args"]))

    async def send(self, method, **params):
        self.n += 1
        fut = asyncio.get_event_loop().create_future()
        self.pending[self.n] = fut
        await self.ws.send(json.dumps({"id": self.n, "method": method, "params": params}))
        return (await fut).get("result", {})

    async def js(self, expression):
        out = await self.send("Runtime.evaluate", expression=expression, returnByValue=True, awaitPromise=True)
        if "exceptionDetails" in out:
            raise RuntimeError(out["exceptionDetails"])
        return out["result"].get("value")

    async def wait_for(self, expression, timeout=40, step=0.25):
        for _ in range(int(timeout / step)):
            if await self.js(expression):
                return True
            await asyncio.sleep(step)
        return False


async def run_session(page, label, button, expected_status):
    """Start fall-19 from the UI, wait for the banner, press `button`."""
    await page.js("document.querySelector('#liveStart').disabled === false")
    await page.js("document.querySelector('#liveStart').click()")
    check(f"{label}: Start button disables itself", await page.wait_for("document.querySelector('#liveStart').disabled === true", 5))
    check(f"{label}: Stop button becomes enabled", await page.wait_for("document.querySelector('#liveStop').disabled === false", 3))
    check(f"{label}: video element shows MJPEG stream",
          await page.wait_for("!document.querySelector('#liveVideo').classList.contains('hidden') && document.querySelector('#liveVideo').src.includes('stream.mjpg')", 10))
    shown = await page.wait_for("!document.querySelector('#alertBanner').classList.contains('hidden')", 40)
    check(f"{label}: alert banner appears after the fall", shown)
    score = await page.js("Number(document.querySelector('#riskScore').textContent)")
    state = await page.js("document.querySelector('#liveBadge').textContent")
    check(f"{label}: risk score shown", score >= 65, f"score={score} badge={state}")
    check(f"{label}: reasons listed", await page.js("document.querySelectorAll('#liveReasons li').length") >= 3)
    check(f"{label}: escalation countdown row visible",
          await page.wait_for("!document.querySelector('#escalationBox').classList.contains('hidden') && document.querySelectorAll('.escalation-row').length >= 1", 8))
    banner_text = await page.js("document.querySelector('#alertDetail').textContent")
    event_id = banner_text.split(" ")[0]
    # The real click:
    await page.js(f"document.querySelector('{button}').click()")
    resolved = await page.wait_for("document.querySelector('#alertBanner').classList.contains('resolved')", 10)
    check(f"{label}: banner switches to 'resolved' after the click", resolved,
          await page.js("document.querySelector('#alertTitle').textContent"))
    check(f"{label}: ack/false buttons hidden once resolved",
          await page.js("document.querySelector('#ackButton').classList.contains('hidden') && document.querySelector('#falseButton').classList.contains('hidden')"))
    check(f"{label}: this event leaves the escalation list",
          await page.wait_for(f"!document.querySelector('#escalationRows').innerText.includes('{event_id}')", 8))
    stored = api(f"/v1/events/{event_id}")
    ack = stored.get("acknowledgement") or {}
    check(f"{label}: server stored the resolution", ack.get("status") == expected_status and ack.get("by") == "Dashboard", str(ack))
    # wait for the session to finish so the Start button is usable again
    check(f"{label}: Start re-enabled when session ends",
          await page.wait_for("document.querySelector('#liveStart').disabled === false", 30))
    return event_id


async def main():
    tab = json.load(urllib.request.urlopen(urllib.request.Request(f"{CDP}/json/new?about:blank", method="PUT")))
    async with websockets.connect(tab["webSocketDebuggerUrl"], max_size=None) as ws:
        page = Page(ws)
        await page.send("Page.enable")
        await page.send("Runtime.enable")
        await page.send("Emulation.setDeviceMetricsOverride", width=1300, height=1700, deviceScaleFactor=1, mobile=False)
        await page.send("Page.navigate", url=BASE + "/")
        check("page loads and WebSocket connects",
              await page.wait_for("document.querySelector('#liveConn').classList.contains('online')", 15))
        check("source dropdown lists the 9 demo videos + webcam",
              await page.wait_for("document.querySelector('#liveSource').options.length === 10", 10),
              str(await page.js("document.querySelector('#liveSource').options.length")))
        check("Stop disabled while idle", await page.js("document.querySelector('#liveStop').disabled === true"))

        # choose fall-19 through the real <select> and fire its change event
        await page.js("""(() => { const s = document.querySelector('#liveSource');
            s.value = [...s.options].find(o => o.textContent.includes('fall-19')).value;
            s.dispatchEvent(new Event('change', {bubbles: true})); })()""")
        check("choosing a fall-/adl- video auto-ticks 'Video URFD'", await page.js("document.querySelector('#liveUrfd').checked"))

        id1 = await run_session(page, "run 1 (Đã kiểm tra)", "#ackButton", "acknowledged")
        await page.js("(() => { const b = document.querySelector('#liveCamera'); b.value = 'CAM-UI-2'; })()")
        id2 = await run_session(page, "run 2 (Cảnh báo giả)", "#falseButton", "false_alarm")
        check("two distinct events were created", id1 != id2, f"{id1} / {id2}")

        # Stop button on a looping session
        await page.js("document.querySelector('#liveLoop').checked = true")
        await page.js("document.querySelector('#liveStart').click()")
        await page.wait_for("document.querySelector('#liveStop').disabled === false", 5)
        await asyncio.sleep(1.5)
        await page.js("document.querySelector('#liveStop').click()")
        check("Stop button ends a looping session",
              await page.wait_for("document.querySelector('#liveStart').disabled === false && document.querySelector('#liveStop').disabled === true", 15))
        check("server reports the session as stopped", api("/v1/live/status")["session"]["state"] == "stopped")

        # history table shows who handled each event
        await page.js("document.querySelector('#refreshEvents').click()")
        await asyncio.sleep(1.0)
        table = await page.js("document.querySelector('#eventRows').innerText")
        check("history table shows 'Đã kiểm tra · Dashboard'", "Đã kiểm tra" in table and "Dashboard" in table)
        check("history table shows 'Cảnh báo giả'", "Cảnh báo giả" in table)
        check("history table shows the risk score badge", "HIGH ·" in table or "HIGH" in table)

        # a reload after an unresolved alert must still show the banner
        await page.js("document.querySelector('#liveLoop').checked = false")
        await page.js("document.querySelector('#liveStart').click()")
        await page.wait_for("!document.querySelector('#alertBanner').classList.contains('hidden')", 40)
        await page.wait_for("document.querySelector('#liveStart').disabled === false", 30)
        await page.send("Page.reload")
        check("after F5 the unanswered alert banner is restored",
              await page.wait_for("!document.querySelector('#alertBanner').classList.contains('hidden') && !document.querySelector('#alertBanner').classList.contains('resolved')", 15))

        shot = await page.send("Page.captureScreenshot", format="png")
        Path(SHOT).write_bytes(base64.b64decode(shot["data"]))
        check("no JavaScript errors in the console", not page.errors, "; ".join(page.errors)[:300])

    failed = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
    sys.exit(1 if failed else 0)


asyncio.run(main())
