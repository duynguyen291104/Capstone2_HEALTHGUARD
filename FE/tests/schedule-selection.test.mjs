import assert from "node:assert/strict";
import { test } from "node:test";
import { loadTs } from "./load-ts.mjs";

const { removableSelection, stoppedSchedulesFor, MAX_SCHEDULE_SELECTION } = loadTs("lib/schedule-selection.ts");
const rows = [
  { id: "active", elder_id: "elder-a", is_active: true },
  { id: "stopped-a", elder_id: "elder-a", is_active: false },
  { id: "stopped-b", elder_id: "elder-a", is_active: false },
  { id: "foreign", elder_id: "elder-b", is_active: false },
];

test("selection excludes active schedules, foreign profiles, stale IDs and duplicate IDs", () => {
  const result = removableSelection("elder-a", rows, { elderId: "elder-a", ids: ["active", "foreign", "missing", "stopped-a", "stopped-a", "stopped-b"] });
  assert.deepEqual(Array.from(result), ["stopped-a", "stopped-b"]);
  assert.equal(stoppedSchedulesFor("elder-a", rows).length, 2);
});

test("changing the care profile clears the effective selection; updated status is rechecked", () => {
  assert.equal(removableSelection("elder-b", rows, { elderId: "elder-a", ids: ["stopped-a"] }).length, 0);
  const updated = rows.map((row) => row.id === "stopped-a" ? { ...row, is_active: true } : row);
  assert.equal(removableSelection("elder-a", updated, { elderId: "elder-a", ids: ["stopped-a"] }).length, 0);
});

test("selection respects the API batch limit", () => {
  const many = Array.from({ length: 120 }, (_, index) => ({ id: `old-${index}`, elder_id: "elder-a", is_active: false }));
  assert.equal(removableSelection("elder-a", many, { elderId: "elder-a", ids: many.map((row) => row.id) }).length, MAX_SCHEDULE_SELECTION);
});
