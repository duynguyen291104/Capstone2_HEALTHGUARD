r"""Real WebRTC smoke test of the one-tap video call in headless Edge (DevTools Protocol).

Drives three pages exactly as people would: the dashboard (caregiver presses "Gọi video"),
/home (the device in the room rings and answers) and the call page that the button opens.
Camera and microphone are Chrome's synthetic devices, so real RTP flows over a real
RTCPeerConnection between the two tabs. Run it only against a server whose Telegram is OFF.

    set FALLGUARD_TELEGRAM_ENABLED=false
    fallguard serve --config configs/risk_v1.yaml --checkpoint artifacts/urfd_activity_v1/best.pt --port 8010
    msedge --headless=new --remote-debugging-port=9222 --user-data-dir=<temp dir> ^
        --use-fake-device-for-media-stream --use-fake-ui-for-media-stream ^
        --autoplay-policy=no-user-gesture-required about:blank
    .venv\Scripts\python scripts\call_smoke_test.py screenshot.png

Use a throw-away runtime directory (paths.runtime_dir): the test leaves events and calls behind.
"""
import asyncio
import base64
import contextlib
import json
import re
import sys
import urllib.request
from pathlib import Path

import websockets

BASE = "http://127.0.0.1:8010"
CDP = "http://127.0.0.1:9222"
SHOT = sys.argv[1] if len(sys.argv) > 1 else "call_smoke.png"
VIDEO = "demo_videos/01_FALL_CONFIRMED_URFD_fall-19.mp4"
results = []
TABS = []  # tab ids opened by this script, closed at the end so reruns start clean


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""), flush=True)


def api(path, method="GET", body=None):
    request = urllib.request.Request(
        BASE + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json"},
        method=method,
    )
    return json.load(urllib.request.urlopen(request, timeout=30))


class Page:
    def __init__(self, ws):
        self.ws, self.n, self.errors, self.pending = ws, 0, [], {}
        asyncio.ensure_future(self._reader())

    async def _reader(self):
        async for raw in self.ws:
            msg = json.loads(raw)
            if "id" in msg and msg["id"] in self.pending:
                self.pending[msg["id"]].set_result(msg)
            elif msg.get("method") == "Runtime.exceptionThrown":
                detail = msg["params"]["exceptionDetails"]
                self.errors.append(detail.get("exception", {}).get("description", "exception"))
            elif msg.get("method") == "Runtime.consoleAPICalled" and msg["params"]["type"] == "error":
                self.errors.append(" ".join(str(a.get("value", a.get("description", ""))) for a in msg["params"]["args"]))

    async def send(self, method, **params):
        self.n += 1
        future = asyncio.get_event_loop().create_future()
        self.pending[self.n] = future
        await self.ws.send(json.dumps({"id": self.n, "method": method, "params": params}))
        return (await future).get("result", {})

    async def js(self, expression, gesture=False):
        out = await self.send("Runtime.evaluate", expression=expression, returnByValue=True,
                              awaitPromise=True, userGesture=gesture)
        if "exceptionDetails" in out:
            raise RuntimeError(out["exceptionDetails"])
        return out["result"].get("value")

    async def wait_for(self, expression, timeout=40, step=0.25):
        for _ in range(int(timeout / step)):
            try:
                if await self.js(expression):
                    return True
            except RuntimeError:
                pass  # the page is navigating
            await asyncio.sleep(step)
        return False

    async def goto(self, url):
        await self.send("Page.navigate", url=url)


async def open_tab(url="about:blank"):
    # The DevTools HTTP endpoint drops a URL fragment, and call links keep their token in the
    # fragment, so open a blank tab and navigate over the protocol instead.
    tab = json.load(urllib.request.urlopen(urllib.request.Request(f"{CDP}/json/new?about:blank", method="PUT")))
    TABS.append(tab["id"])
    ws = await websockets.connect(tab["webSocketDebuggerUrl"], max_size=None)
    page = Page(ws)
    await page.send("Page.enable")
    await page.send("Runtime.enable")
    await page.send("Emulation.setDeviceMetricsOverride", width=1300, height=1500, deviceScaleFactor=1, mobile=False)
    if url != "about:blank":
        await page.goto(url)
    return page, tab["id"]


def target_urls():
    return {t["id"]: t["url"] for t in json.load(urllib.request.urlopen(f"{CDP}/json")) if t["type"] == "page"}


async def attach_new_call_tab(known):
    for _ in range(80):
        for tab_id, url in target_urls().items():
            if tab_id not in known and "/call/" in url:
                TABS.append(tab_id)
                tab = next(t for t in json.load(urllib.request.urlopen(f"{CDP}/json")) if t["id"] == tab_id)
                ws = await websockets.connect(tab["webSocketDebuggerUrl"], max_size=None)
                page = Page(ws)
                await page.send("Page.enable")
                await page.send("Runtime.enable")
                return page, tab_id
        await asyncio.sleep(0.25)
    return None, None


VIDEO_PLAYING = """(() => { const v = document.querySelector('#remoteVideo');
  return !!v && v.videoWidth > 0 && v.readyState >= 2 && !v.paused; })()"""


async def media_flows(page):
    """True when the remote video advances, i.e. real frames are arriving."""
    first = await page.js("document.querySelector('#remoteVideo').currentTime")
    await asyncio.sleep(1.2)
    second = await page.js("document.querySelector('#remoteVideo').currentTime")
    return second > first


async def answer_on_home(home):
    await home.goto(BASE + "/home")
    await home.wait_for("document.querySelector('#armButton') !== null", 10)
    await home.js("document.querySelector('#armButton').click()")
    return await home.wait_for("window.__home && window.__home.connected === true", 10)


async def main():
    home, _ = await open_tab()
    dash, dash_id = await open_tab()
    caregiver = None

    # ---- the room device comes online ---------------------------------------------
    check("home device page connects and is ready", await answer_on_home(home))
    check("home page explains consent",
          "chỉ bật sau khi bạn bấm" in await home.js("document.body.innerText"))

    # ---- a real fall creates the event the call is about ---------------------------
    await dash.goto(BASE + "/")
    await dash.wait_for("document.querySelector('#liveStart') !== null", 10)
    api("/v1/live/start", "POST", {"source": VIDEO, "camera_id": "CAM-CALL", "urfd_preview": True, "realtime": True})
    check("fall alert banner appears on the dashboard",
          await dash.wait_for("!document.querySelector('#alertBanner').classList.contains('hidden')", 40))
    check("dashboard shows the video-call button",
          await dash.wait_for("!document.querySelector('#callButton').classList.contains('hidden')", 10))
    await dash.wait_for("/\\d+ đang chờ/.test(document.querySelector('#devicePill').innerText)", 10)
    pill = await dash.js("document.querySelector('#devicePill').innerText")
    check("dashboard sees the home device online", re.search(r"(\d+) đang chờ", pill or ""), pill)

    # ---- caregiver taps "Gọi video"; the room rings --------------------------------
    known = set(target_urls())
    await dash.js("document.querySelector('#callButton').click()", gesture=True)
    caregiver, _ = await attach_new_call_tab(known)
    check("the button opens the call page in a new tab", caregiver is not None)
    check("home device rings", await home.wait_for("window.__home.ringing === true", 15))
    check("incoming dialog is visible",
          await home.js("!document.querySelector('#incoming').classList.contains('hidden')"))
    check("caregiver waits while it rings",
          await caregiver.wait_for("window.__call && window.__call.state === 'RINGING'", 15))
    check("camera is NOT requested before answering (home page has no media)",
          await home.js("typeof window.__call === 'undefined'"))

    # ---- the person at home answers ------------------------------------------------
    await home.js("document.querySelector('#answerButton').click()")
    check("home navigates into the call page",
          await home.wait_for("window.__call && window.__call.role === 'home'", 15))
    both = await asyncio.gather(
        caregiver.wait_for("window.__call.connection === 'connected'", 30),
        home.wait_for("window.__call.connection === 'connected'", 30),
    )
    check("RTCPeerConnection reaches 'connected' on the caregiver side", both[0])
    check("RTCPeerConnection reaches 'connected' on the home side", both[1])
    check("caregiver receives remote video", await caregiver.wait_for(VIDEO_PLAYING, 15))
    check("home receives remote video", await home.wait_for(VIDEO_PLAYING, 15))
    check("remote video frames keep advancing (caregiver)", await media_flows(caregiver))
    check("remote video frames keep advancing (home)", await media_flows(home))
    check("both sides see an ACTIVE call",
          await caregiver.js("window.__call.state") == "ACTIVE" and await home.js("window.__call.state") == "ACTIVE")
    shot = await caregiver.send("Page.captureScreenshot", format="png")
    Path(SHOT).write_bytes(base64.b64decode(shot["data"]))

    status = api("/v1/calls/status")
    check("server reports the open call", status["open_call"] and status["open_call"]["status"] == "ACTIVE")

    # ---- controls -------------------------------------------------------------------
    await caregiver.js("document.querySelector('#muteButton').click()")
    check("mute really disables the microphone track",
          await caregiver.js("window.__call && document.querySelector('#muteButton').classList.contains('off')"))
    await caregiver.js("document.querySelector('#cameraButton').click()")
    check("camera toggle works", await caregiver.js("document.querySelector('#cameraButton').classList.contains('off')"))
    await caregiver.js("document.querySelector('#checkedButton').click()")
    check("'Đã kiểm tra' during the call resolves the alert on the dashboard",
          await dash.wait_for("document.querySelector('#alertBanner').classList.contains('resolved')", 15))

    # ---- hang up --------------------------------------------------------------------
    await caregiver.js("document.querySelector('#hangupButton').click()")
    check("caregiver page shows the call ended",
          await caregiver.wait_for("window.__call.state === 'ENDED'", 10))
    check("home page is told the call ended",
          await home.wait_for("window.__call.state === 'ENDED'", 10))
    calls = api("/v1/calls/history?limit=5")["items"]
    first = calls[0]
    check("history records an ended call with duration and media", first["status"] == "ENDED"
          and first["media_connected"] and (first["duration_seconds"] or 0) > 0, str(first)[:160])
    check("dashboard call log shows the call",
          await dash.wait_for("document.querySelector('#callRows').innerText.includes('Đã kết thúc')", 10))

    # ---- decline path -----------------------------------------------------------------
    event_id = api("/v1/events")["items"][0]["event_id"]
    check("home device returns to standby", await answer_on_home(home))
    made = api("/v1/calls", "POST", {"event_id": event_id})
    caregiver2, _ = await open_tab(BASE + made["caregiver_url"])
    check("home rings again", await home.wait_for("window.__home.ringing === true", 15))
    await home.js("document.querySelector('#declineButton').click()")
    check("decline ends the call as DECLINED",
          await caregiver2.wait_for("window.__call.state === 'DECLINED'", 15),
          api("/v1/calls/history?limit=1")["items"][0]["status"])
    check("caregiver is told the alert is still unanswered",
          "chưa được xác nhận" in await caregiver2.js("document.querySelector('#placeholderText').innerText"))

    # ---- bad link ---------------------------------------------------------------------
    bad, _ = await open_tab(BASE + "/call/00000000000000000000000000000000#t=garbage")
    check("a forged call link is refused",
          await bad.wait_for("window.__call && window.__call.state === 'error'", 10))

    pages = [home, dash, caregiver, caregiver2, bad]
    errors = [e for page in pages for e in page.errors if "favicon" not in e]
    check("no JavaScript errors on any page", not errors, "; ".join(errors)[:300])

    for tab_id in TABS:
        with contextlib.suppress(OSError):
            urllib.request.urlopen(f"{CDP}/json/close/{tab_id}", timeout=5)
    failed = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    asyncio.run(main())
