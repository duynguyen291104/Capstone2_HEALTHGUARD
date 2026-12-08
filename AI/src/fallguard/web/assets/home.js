/* Device in the monitored room: waits for calls and rings. The camera and microphone are
   only opened on the call page, after the person presses "Trả lời". */
const $ = (selector) => document.querySelector(selector);
const params = new URLSearchParams(location.hash.slice(1));
if (params.get("d")) localStorage.setItem("fg_device_token", params.get("d"));
const deviceToken = () => localStorage.getItem("fg_device_token") || $("#deviceToken").value.trim();

const ui = {
  pill: $("#homePill"), status: $("#homeStatus"), arm: $("#armButton"), armCard: $("#armCard"),
  incoming: $("#incoming"), detail: $("#incomingDetail"), answer: $("#answerButton"),
  decline: $("#declineButton"), toast: $("#toast"), tokenRow: $("#tokenRow"),
};
const home = { socket: null, retry: 0, audio: null, ringTimer: null, current: null, armed: false };
window.__home = { connected: false, ringing: false, armed: false };

function showToast(message) {
  ui.toast.textContent = message;
  ui.toast.classList.add("show");
  window.setTimeout(() => ui.toast.classList.remove("show"), 3000);
}

function setStatus(text, tone) {
  ui.status.textContent = text;
  ui.pill.classList.toggle("online", tone === "ok");
  ui.pill.classList.toggle("offline", tone === "bad");
}

/* ---- ringtone (WebAudio; needs one user gesture, hence the arm button) ----------- */
function beep() {
  if (!home.audio) return;
  const oscillator = home.audio.createOscillator();
  const gain = home.audio.createGain();
  oscillator.frequency.value = 880;
  gain.gain.setValueAtTime(0.0001, home.audio.currentTime);
  gain.gain.exponentialRampToValueAtTime(0.25, home.audio.currentTime + 0.05);
  gain.gain.exponentialRampToValueAtTime(0.0001, home.audio.currentTime + 0.45);
  oscillator.connect(gain).connect(home.audio.destination);
  oscillator.start();
  oscillator.stop(home.audio.currentTime + 0.5);
}

function startRinging() {
  stopRinging();
  beep();
  home.ringTimer = window.setInterval(beep, 1200);
  if (navigator.vibrate) navigator.vibrate([400, 200, 400]);
}

function stopRinging() {
  window.clearInterval(home.ringTimer);
  home.ringTimer = null;
}

function showIncoming(item) {
  home.current = item;
  window.__home.ringing = true;
  ui.detail.textContent = `Sự kiện ${item.call.event_id}. Người chăm sóc muốn gọi video cho bạn.`;
  ui.incoming.classList.remove("hidden");
  ui.armCard.classList.add("hidden");
  startRinging();
}

function clearIncoming(message) {
  stopRinging();
  home.current = null;
  home.busy = false;
  ui.answer.disabled = ui.decline.disabled = false;
  window.__home.ringing = false;
  ui.incoming.classList.add("hidden");
  ui.armCard.classList.remove("hidden");
  if (message) showToast(message);
}

async function act(action) {
  const item = home.current;
  if (!item || home.busy) return;  // a second tap while the first is in flight does nothing
  home.busy = true;
  ui.answer.disabled = ui.decline.disabled = true;
  stopRinging();
  try {
    const response = await fetch(`/v1/calls/${item.call.call_id}/${action}`, {
      method: "POST", headers: { "Content-Type": "application/json", "X-Call-Token": item.join_token }, body: "{}",
    });
    if (!response.ok) throw new Error((await response.json().catch(() => ({}))).detail || `HTTP ${response.status}`);
    if (action === "accept") {
      location.href = `/call/${item.call.call_id}#t=${item.join_token}`;
    } else {
      clearIncoming("Đã từ chối cuộc gọi.");
    }
  } catch (error) {
    clearIncoming(`Không thể ${action === "accept" ? "trả lời" : "từ chối"}: ${error.message}`);
  }
}

/* ---- device channel ---------------------------------------------------------------- */
function connect() {
  const scheme = location.protocol === "https:" ? "wss" : "ws";
  const socket = new WebSocket(`${scheme}://${location.host}/v1/calls/device/ws?token=${encodeURIComponent(deviceToken())}`);
  home.socket = socket;
  socket.addEventListener("open", () => {
    home.retry = 0;
    window.__home.connected = true;
    setStatus("Sẵn sàng nhận cuộc gọi", "ok");
  });
  socket.addEventListener("message", (event) => {
    const message = JSON.parse(event.data);
    if (message.type === "hello" && message.ringing.length) showIncoming(message.ringing[0]);
    else if (message.type === "incoming") showIncoming(message);
    else if (message.type === "call_closed" && home.current && home.current.call.call_id === message.call_id) {
      clearIncoming(message.status === "ACTIVE" ? "" : "Cuộc gọi đã kết thúc.");
    }
  });
  socket.addEventListener("close", (event) => {
    window.__home.connected = false;
    if (event.code === 4401) {
      home.socket = null;
      setStatus("Chưa được phép — nhập mã thiết bị", "bad");
      ui.tokenRow.classList.remove("hidden");
      return;
    }
    setStatus("Mất kết nối — đang thử lại", "bad");
    home.retry = Math.min(home.retry + 1, 6);
    window.setTimeout(connect, 500 * 2 ** home.retry);
  });
  socket.addEventListener("error", () => socket.close());
}

ui.arm.addEventListener("click", () => {
  const Context = window.AudioContext || window.webkitAudioContext;
  if (Context && !home.audio) home.audio = new Context();
  if (home.audio && home.audio.state === "suspended") home.audio.resume();
  if ($("#deviceToken").value.trim()) localStorage.setItem("fg_device_token", $("#deviceToken").value.trim());
  home.armed = true;
  window.__home.armed = true;
  ui.arm.disabled = true;
  ui.arm.querySelector("span").textContent = "Đã bật chuông";
  if (!home.socket) connect();  // retry after the device code was entered
});
ui.answer.addEventListener("click", () => act("accept"));
ui.decline.addEventListener("click", () => act("decline"));

connect();
