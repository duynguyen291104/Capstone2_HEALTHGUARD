import assert from "node:assert/strict";
import { test } from "node:test";
import { loadTs } from "./load-ts.mjs";

const { CAMERA_ROOMS, defaultCameraConfig, isPrivateCameraIp, validateCameraConfig, restoreCameraConfig } = loadTs("lib/camera-config.ts");

test("four separate room configurations use DroidCam by default", () => {
  assert.equal(CAMERA_ROOMS.length, 4);
  assert.equal(new Set(CAMERA_ROOMS).size, 4);
  for (let slot = 0; slot < 4; slot += 1) {
    const config = defaultCameraConfig(slot);
    assert.equal(config.name, CAMERA_ROOMS[slot]);
    assert.equal(config.source, "droidcam");
    assert.equal(config.ip, "");
    assert.equal(config.port, "4747");
  }
});

test("phone sources accept Wi-Fi IPv4 addresses and reject public, loopback and arbitrary URLs", () => {
  for (const ip of ["192.168.1.101", "10.0.0.25", "172.16.0.1", "172.31.255.254"]) assert.equal(isPrivateCameraIp(ip), true);
  for (const ip of ["127.0.0.1", "169.254.169.254", "8.8.8.8", "0.0.0.0", "172.32.0.1", "192.168.1.999", "192.168.1.01", "phone.local", "http://192.168.1.101:4747/video"]) assert.equal(isPrivateCameraIp(ip), false);
  const config = { ...defaultCameraConfig(0), ip: "192.168.1.101" };
  assert.equal(validateCameraConfig(config), null);
  for (const port of ["0", "65536", "-1", "1.5", "4747/", ""]) assert.match(validateCameraConfig({ ...config, port }), /Port/);
  assert.match(validateCameraConfig({ ...config, name: " " }), /khu vực/);
  assert.equal(validateCameraConfig({ ...config, source: "device", ip: "", index: "9" }), null);
  assert.match(validateCameraConfig({ ...config, source: "device", index: "10" }), /camera trên máy/);
});

test("stored configuration restores independent inputs and tolerates corrupt browser storage", () => {
  const saved = { name: "Cầu thang", source: "device", ip: "192.168.1.105", port: "4747", index: "3" };
  const restored = restoreCameraConfig(JSON.stringify(saved), 0);
  for (const key of Object.keys(saved)) assert.equal(restored[key], saved[key]);
  for (const raw of [null, "bad JSON", "null", "3"]) assert.equal(restoreCameraConfig(raw, 1).name, CAMERA_ROOMS[1]);
  const safe = restoreCameraConfig(JSON.stringify({ ...saved, device_code: "do-not-save", session_id: "do-not-save" }), 0);
  assert.equal("device_code" in safe, false);
  assert.equal("session_id" in safe, false);
});
