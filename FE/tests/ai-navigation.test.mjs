import assert from "node:assert/strict";
import { test } from "node:test";
import { loadTs } from "./load-ts.mjs";

const { AI_SECTIONS, canAccessAi } = loadTs("lib/ai-navigation.ts");

test("monitoring keeps the four existing destinations and has no legacy AI pages", () => {
  assert.deepEqual(Array.from(AI_SECTIONS, (item) => item.upstream), ["/", "/ask", "/analytics", "/home"]);
  assert.equal(new Set(AI_SECTIONS.map((item) => item.href)).size, 4);
  assert.ok(AI_SECTIONS.every((item) => !["/te-nga", "/phan-tich-video"].includes(item.href)));
});

test("only an identified OWNER can enter the monitoring workspace", () => {
  for (const role of [undefined, "", "CAREGIVER", "ADMIN", "owner"]) assert.equal(canAccessAi(role), false);
  assert.equal(canAccessAi("OWNER"), true);
});
