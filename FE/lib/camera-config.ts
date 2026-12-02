export const CAMERA_ROOMS = ["Phòng khách", "Phòng ngủ", "Nhà bếp", "Ban công"] as const;

export type CameraConfig = {
  name: string;
  source: "droidcam" | "device";
  ip: string;
  port: string;
  index: string;
};

export function defaultCameraConfig(slot: number): CameraConfig {
  return { name: CAMERA_ROOMS[slot] ?? `Camera ${slot + 1}`, source: "droidcam", ip: "", port: "4747", index: String(slot) };
}

export function isPrivateCameraIp(value: string): boolean {
  const parts = value.split(".");
  if (parts.length !== 4 || parts.some(part => !/^(0|[1-9]\d{0,2})$/.test(part) || Number(part) > 255)) return false;
  const [a, b] = parts.map(Number);
  return a === 10 || (a === 172 && b >= 16 && b <= 31) || (a === 192 && b === 168);
}

export function validateCameraConfig(config: CameraConfig): string | null {
  if (!config.name.trim() || config.name.trim().length > 80) return "Tên khu vực cần từ 1 đến 80 ký tự.";
  if (config.source === "device") return /^\d$/.test(config.index) ? null : "Số camera trên máy cần từ 0 đến 9.";
  if (config.source !== "droidcam" || !isPrivateCameraIp(config.ip.trim())) return "Nhập IP Wi-Fi riêng của điện thoại, ví dụ 192.168.1.101; không nhập đường dẫn http://.";
  if (!/^\d{1,5}$/.test(config.port) || Number(config.port) < 1 || Number(config.port) > 65535) return "Port DroidCam cần từ 1 đến 65535, thường là 4747.";
  return null;
}

export function restoreCameraConfig(raw: string | null, slot: number): CameraConfig {
  const fallback = defaultCameraConfig(slot);
  if (!raw) return fallback;
  try {
    const parsed = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object") return fallback;
    return {
      name: typeof parsed.name === "string" ? parsed.name.slice(0, 80) : fallback.name,
      source: parsed.source === "device" ? "device" : "droidcam",
      ip: typeof parsed.ip === "string" ? parsed.ip.slice(0, 15) : "",
      port: typeof parsed.port === "string" ? parsed.port.slice(0, 5) : fallback.port,
      index: typeof parsed.index === "string" ? parsed.index.slice(0, 1) : fallback.index,
    };
  } catch { return fallback; }
}
