r"""Stability test of the video call in headless Edge: repeated calls plus failure scenarios.

Complements ``call_smoke_test.py`` (one happy path) by repeating whole calls and breaking
them on purpose: reloading either page mid-call, dropping the signalling socket, hanging up
from the room, cancelling while it rings, ringing out with nobody home, double-tapping
Answer, ringing two devices at once, and a server restart in the middle of a call.

Setup is the same as the smoke test, with ``calls.ring_timeout_seconds: 8`` and a fixed
``FALLGUARD_CALLS_SECRET`` so call links survive the restart check. Telegram must be OFF.

    set CALL_STRESS_CYCLES=5                 (default 5)
    .venv\Scripts\python scripts\call_stress_test.py

Server-restart check (two phases, restart the server in between):

    set CALL_STRESS_MODE=leave_active  &  python scripts\call_stress_test.py   (leaves a call ACTIVE)
    ... stop and start the server again ...
    set CALL_STRESS_MODE=after_restart &  python scripts\call_stress_test.py
"""
import asyncio
import contextlib
import json
import os
import statistics
import sys
import time
import urllib.request

import call_smoke_test as smoke
from call_smoke_test import (
    CDP,
    VIDEO,
    VIDEO_PLAYING,
    api,
    check,
    media_flows,
    open_tab,
    results,
    target_urls,
)

CYCLES = int(os.environ.get("CALL_STRESS_CYCLES", "5"))
MODE = os.environ.get("CALL_STRESS_MODE", "all")
RING_TIMEOUT = 8.0  # must match the server config used for the run

CONNECTED = "window.__call && window.__call.connection === 'connected'"
FRESH_CONNECTED = "window.__call && window.__call.generation > {gen} && window.__call.connection === 'connected'"


def open_calls():
    status = api("/v1/calls/status")
    return status["open_call"]


async def ensure_event():
    items = api("/v1/events")["items"]
    if items:
        return items[0]["event_id"]
    api("/v1/live/start", "POST", {"source": VIDEO, "camera_id": "CAM-STRESS", "urfd_preview": True, "realtime": False})
    for _ in range(160):
        items = api("/v1/events")["items"]
        if items:
            return items[0]["event_id"]
        await asyncio.sleep(0.5)
    raise SystemExit("could not create a fall event")


def end_open_call(event_id):
    """Hang up whatever is open (re-asking for the same event returns it with a fresh token)."""
    call = open_calls()
    if not call:
        return
    made = api("/v1/calls", "POST", {"event_id": call["event_id"]})
    token = made["join_token"]
    request = urllib.request.Request(
        f"{smoke.BASE}/v1/calls/{made['call']['call_id']}/hangup", data=b"{}", method="POST",
        headers={"Content-Type": "application/json", "X-Call-Token": token},
    )
    urllib.request.urlopen(request, timeout=10).read()


async def arm(home):
    await home.goto(smoke.BASE + "/home")
    await home.wait_for("document.querySelector('#armButton') !== null", 10)
    await home.js("document.querySelector('#armButton').click()")
    return await home.wait_for("window.__home && window.__home.connected === true", 10)


async def connect_pair(home, event_id):
    """Place a call, ring the room, answer; return (caregiver page, call, seconds to connect)."""

    assert await arm(home), "home device did not come online"
    made = api("/v1/calls", "POST", {"event_id": event_id})
    caregiver, _ = await open_tab(smoke.BASE + made["caregiver_url"])
    if not await home.wait_for("window.__home.ringing === true", 15):
        raise AssertionError("room never rang")
    started = time.perf_counter()
    await home.js("document.querySelector('#answerButton').click()")
    both = await asyncio.gather(
        caregiver.wait_for(CONNECTED, 30), home.wait_for("window.__call && " + CONNECTED.split("&& ", 1)[1], 30)
    )
    elapsed = time.perf_counter() - started
    if not all(both):
        raise AssertionError("pair did not connect")
    return caregiver, made["call"]["call_id"], elapsed


async def both_flow(a, b):
    ok_a, ok_b = await asyncio.gather(
        a.wait_for(VIDEO_PLAYING, 15), b.wait_for(VIDEO_PLAYING, 15)
    )
    return ok_a and ok_b and await media_flows(a) and await media_flows(b)


async def close_tab(page):
    await page.ws.close()


def history_first():
    return api("/v1/calls/history?limit=1")["items"][0]


# ------------------------------------------------------------------------- scenarios


async def scenario_repeat(home, event_id):
    times, failures = [], 0
    for index in range(CYCLES):
        try:
            caregiver, call_id, elapsed = await connect_pair(home, event_id)
            times.append(elapsed)
            flowing = await both_flow(caregiver, home)
            await caregiver.js("document.querySelector('#hangupButton').click()")
            ended = await caregiver.wait_for("window.__call.state === 'ENDED'", 10) and await home.wait_for(
                "window.__call.state === 'ENDED'", 10)
            released = not await caregiver.js("window.__call.mediaActive()") and not await home.js(
                "window.__call.mediaActive()")
            row = history_first()
            good = flowing and ended and released and row["status"] == "ENDED" and row["media_connected"]
            if not good:
                failures += 1
                print(f"  cycle {index + 1}: flowing={flowing} ended={ended} released={released} row={row['status']}")
            await close_tab(caregiver)
        except AssertionError as error:
            failures += 1
            print(f"  cycle {index + 1}: {error}")
            end_open_call(event_id)
    check(f"{CYCLES} consecutive calls all connect, flow, end cleanly and release camera/mic", failures == 0,
          f"connect time min/avg/max = {min(times):.1f}/{statistics.mean(times):.1f}/{max(times):.1f}s" if times else "")
    check("no call is left open afterwards", open_calls() is None)


async def scenario_reload(home, event_id, who):
    caregiver, _, _ = await connect_pair(home, event_id)
    reloaded, other = (caregiver, home) if who == "caregiver" else (home, caregiver)
    other_gen = await other.js("window.__call.generation")
    await reloaded.send("Page.reload")
    back = await reloaded.wait_for(CONNECTED, 40)
    renegotiated = await other.wait_for(FRESH_CONNECTED.format(gen=other_gen), 40)
    flowing = await both_flow(caregiver, home)
    check(f"{who} reloads mid-call: it reconnects", back)
    check(f"{who} reloads mid-call: the peer renegotiates", renegotiated)
    check(f"{who} reloads mid-call: video flows again both ways and the call is still ACTIVE",
          flowing and (open_calls() or {}).get("status") == "ACTIVE")
    end_open_call(event_id)
    await close_tab(caregiver)


async def scenario_socket_drop(home, event_id):
    caregiver, _, _ = await connect_pair(home, event_id)
    gens = (await caregiver.js("window.__call.generation"), await home.js("window.__call.generation"))
    for page in (caregiver, home):
        await page.js("window.__call.dropSocket()")
    reconnected = await asyncio.gather(
        caregiver.wait_for("window.__call.socketOpen === true && window.__call.reconnects >= 1", 20),
        home.wait_for("window.__call.socketOpen === true && window.__call.reconnects >= 1", 20),
    )
    await asyncio.sleep(2)
    same_media = (await caregiver.js("window.__call.generation"), await home.js("window.__call.generation")) == gens
    check("signalling socket dropped on both sides: both reconnect on their own", all(reconnected))
    check("a signalling blip does not disturb media or the call",
          same_media and await both_flow(caregiver, home) and (open_calls() or {}).get("status") == "ACTIVE")
    end_open_call(event_id)
    await close_tab(caregiver)


async def scenario_home_hangup(home, event_id):
    caregiver, _, _ = await connect_pair(home, event_id)
    await home.js("document.querySelector('#hangupButton').click()")
    ok = await caregiver.wait_for("window.__call.state === 'ENDED'", 10)
    check("hanging up from the room ends the call for the caregiver",
          ok and history_first()["end_reason"] == "hangup:home", history_first()["end_reason"])
    await close_tab(caregiver)


async def scenario_cancel_while_ringing(home, event_id):
    assert await arm(home)
    made = api("/v1/calls", "POST", {"event_id": event_id})
    caregiver, _ = await open_tab(smoke.BASE + made["caregiver_url"])
    await home.wait_for("window.__home.ringing === true", 15)
    await caregiver.wait_for("window.__call && window.__call.state === 'RINGING'", 15)
    await caregiver.js("document.querySelector('#hangupButton').click()")
    stopped = await home.wait_for("window.__home.ringing === false", 10)
    check("caregiver cancels before answer: the room stops ringing", stopped)
    check("caregiver cancels before answer: recorded as CANCELLED", history_first()["status"] == "CANCELLED",
          history_first()["status"])
    await close_tab(caregiver)


async def scenario_ring_timeout(home, event_id):
    assert await arm(home)
    made = api("/v1/calls", "POST", {"event_id": event_id})
    caregiver, _ = await open_tab(smoke.BASE + made["caregiver_url"])
    await home.wait_for("window.__home.ringing === true", 15)
    began = time.perf_counter()
    missed = await caregiver.wait_for("window.__call.state === 'MISSED'", RING_TIMEOUT + 10)
    elapsed = time.perf_counter() - began
    check("nobody answers: the call becomes MISSED about on time", missed and RING_TIMEOUT - 2 <= elapsed <= RING_TIMEOUT + 4,
          f"{elapsed:.1f}s for a {RING_TIMEOUT:.0f}s timeout")
    check("nobody answers: caregiver is told the alert is still open",
          "chưa được xác nhận" in await caregiver.js("document.querySelector('#placeholderText').innerText"))
    check("nobody answers: the room stops ringing", await home.wait_for("window.__home.ringing === false", 10))
    check("nobody answers: media was never opened", not await caregiver.js("window.__call.mediaActive()"))
    check("a new call can be placed right after a missed one", open_calls() is None)
    await close_tab(caregiver)


async def scenario_double_tap(home, event_id):
    assert await arm(home)
    made = api("/v1/calls", "POST", {"event_id": event_id})
    caregiver, _ = await open_tab(smoke.BASE + made["caregiver_url"])
    await home.wait_for("window.__home.ringing === true", 15)
    await home.js("(() => { const b = document.querySelector('#answerButton'); b.click(); b.click(); b.click(); })()")
    ok = await asyncio.gather(
        caregiver.wait_for(CONNECTED, 30), home.wait_for("window.__call && " + CONNECTED.split("&& ", 1)[1], 30))
    check("triple-tapping Answer still yields exactly one working call", all(ok) and (open_calls() or {}).get("status") == "ACTIVE")
    end_open_call(event_id)
    await close_tab(caregiver)


async def scenario_two_devices(home, event_id):
    home2, _ = await open_tab()
    assert await arm(home) and await arm(home2)
    made = api("/v1/calls", "POST", {"event_id": event_id})
    caregiver, _ = await open_tab(smoke.BASE + made["caregiver_url"])
    both_ring = await asyncio.gather(
        home.wait_for("window.__home.ringing === true", 15), home2.wait_for("window.__home.ringing === true", 15))
    check("two devices in the house both ring", all(both_ring))
    await home.js("document.querySelector('#answerButton').click()")
    check("when one answers, the other stops ringing", await home2.wait_for("window.__home.ringing === false", 10))
    ok = await asyncio.gather(
        caregiver.wait_for(CONNECTED, 30), home.wait_for("window.__call && " + CONNECTED.split("&& ", 1)[1], 30))
    check("the call connects with the device that answered", all(ok))
    end_open_call(event_id)
    await close_tab(caregiver)
    await close_tab(home2)


# ------------------------------------------------------------------------- restart check


async def leave_active(home, event_id):
    caregiver, call_id, _ = await connect_pair(home, event_id)
    print(f"LEFT_ACTIVE {call_id}")
    check("a call is left ACTIVE for the restart check", open_calls() and (open_calls() or {}).get("call_id") == call_id)
    return caregiver


async def after_restart():
    call_pages = []
    for tab in json.load(urllib.request.urlopen(f"{CDP}/json")):
        if tab["type"] == "page" and "/call/" in tab["url"]:
            import websockets

            page = smoke.Page(await websockets.connect(tab["webSocketDebuggerUrl"], max_size=None))
            await page.send("Runtime.enable")
            call_pages.append(page)
    check("the call pages from before the restart are still open", len(call_pages) >= 2, str(len(call_pages)))
    row = history_first()
    check("the interrupted call was closed as FAILED/server_restart in history",
          (row["status"], row["end_reason"]) == ("FAILED", "server_restart"), str((row["status"], row["end_reason"])))
    check("the server shows no open call", open_calls() is None)
    for index, page in enumerate(call_pages):
        ended = await page.wait_for("window.__call && window.__call.state === 'FAILED'", 30)
        check(f"stale call page {index + 1} gives up cleanly instead of spinning", ended)
        check(f"stale call page {index + 1} released the camera and microphone",
              not await page.js("window.__call.mediaActive()"))
    home = call_pages[0]
    del home


# ------------------------------------------------------------------------------ main


async def main():
    if MODE == "after_restart":
        await after_restart()
    else:
        home, _ = await open_tab()
        event_id = await ensure_event()
        end_open_call(event_id)
        if MODE == "leave_active":
            await leave_active(home, event_id)
        else:
            await scenario_repeat(home, event_id)
            await scenario_reload(home, event_id, "caregiver")
            await scenario_reload(home, event_id, "home")
            await scenario_socket_drop(home, event_id)
            await scenario_home_hangup(home, event_id)
            await scenario_cancel_while_ringing(home, event_id)
            await scenario_ring_timeout(home, event_id)
            await scenario_double_tap(home, event_id)
            await scenario_two_devices(home, event_id)
            errors = [e for e in home.errors if "favicon" not in e]
            check("no JavaScript errors on the room device across all scenarios", not errors, "; ".join(errors)[:200])
        if MODE != "leave_active":
            for tab_id in set(smoke.TABS) | set(target_urls()):
                with contextlib.suppress(OSError):
                    urllib.request.urlopen(f"{CDP}/json/close/{tab_id}", timeout=5)
    failed = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    asyncio.run(main())
