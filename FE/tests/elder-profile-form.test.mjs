import assert from "node:assert/strict";
import { test } from "node:test";
import { loadTs } from "./load-ts.mjs";

const { EMPTY_ELDER_FORM, validateElderForm, elderDraftKey, saveElderDraft, archiveElderDraft, readElderDraft, clearElderDraft } = loadTs("lib/elder-profile-form.ts");
const valid = { full_name: "Nguyễn Văn An", date_of_birth: "1960-01-01", sex: "MALE", height_cm: "165.5", weight_kg: "60", mobility_level: "INDEPENDENT", sleep_habits: "Ngủ 22h đến 6h", emergency_contact_name: "Nguyễn Thị Bình", emergency_contact_phone: "0912345678" };
const today = "2026-12-09";

function storage() {
  const values = new Map();
  return { getItem: (key) => values.get(key) ?? null, setItem: (key, value) => values.set(key, value), removeItem: (key) => values.delete(key) };
}

test("all nine visible profile fields are required; selecting a real sex is explicit", () => {
  assert.equal(Object.keys(validateElderForm(EMPTY_ELDER_FORM, today)).length, 9);
  assert.equal(Object.keys(validateElderForm(valid, today)).length, 0);
  for (const field of Object.keys(valid)) assert.ok(validateElderForm({ ...valid, [field]: "" }, today)[field], field);
  assert.ok(validateElderForm({ ...valid, sex: "UNDISCLOSED" }, today).sex);
});

test("phone requires exactly ten ASCII digits starting with zero", () => {
  for (const phone of ["29292929", "9123456789", "091234567", "09123456789", "+84912345678", "091 234 5678", "0912abc678", "０９１２３４５６７８"]) {
    assert.ok(validateElderForm({ ...valid, emergency_contact_phone: phone }, today).emergency_contact_phone, phone);
  }
  assert.equal(validateElderForm({ ...valid, emergency_contact_phone: " 0912345678 " }, today).emergency_contact_phone, undefined);
});

test("dates and numeric fields reject impossible values and preserve legitimate decimals", () => {
  for (const date of ["2026-02-30", "2027-01-01"]) assert.ok(validateElderForm({ ...valid, date_of_birth: date }, today).date_of_birth);
  for (const height of ["NaN", "Infinity", "29", "251", "1e2", "165.123"]) assert.ok(validateElderForm({ ...valid, height_cm: height }, today).height_cm);
  for (const weight of ["0", "401", "-5"]) assert.ok(validateElderForm({ ...valid, weight_kg: weight }, today).weight_kg);
  assert.equal(validateElderForm({ ...valid, height_cm: "30", weight_kg: "400.00" }, today).height_cm, undefined);
});

test("draft survives closing/reopening; choosing its name can restore the complete record", () => {
  const store = storage(), key = elderDraftKey("owner-a", "group-a");
  saveElderDraft(key, valid, store);
  assert.equal(readElderDraft(key, store).current.height_cm, "165.5");
  archiveElderDraft(key, valid, store);
  const suggestion = readElderDraft(key, store).history[0];
  assert.equal(suggestion.full_name, valid.full_name);
  assert.equal(suggestion.emergency_contact_phone, valid.emergency_contact_phone);
  assert.equal(suggestion.sleep_habits, valid.sleep_habits);
});

test("drafts and suggestions are isolated across users, groups and edited profiles", () => {
  const store = storage(), key = elderDraftKey("owner-a", "group-a");
  archiveElderDraft(key, valid, store);
  for (const other of [elderDraftKey("owner-b", "group-a"), elderDraftKey("owner-a", "group-b"), elderDraftKey("owner-a", "group-a", "existing-elder")]) {
    assert.equal(readElderDraft(other, store).current, null);
    assert.equal(readElderDraft(other, store).history.length, 0);
  }
  assert.equal(elderDraftKey(undefined, "group-a"), null);
  clearElderDraft(key, store);
  assert.equal(readElderDraft(key, store).current, null);
  assert.equal(readElderDraft(key, store).history.length, 0);
});

test("history is bounded and corrupted/blocked storage cannot break profile entry", () => {
  const store = storage(), key = elderDraftKey("history-owner", "group-a");
  for (let i = 0; i < 8; i++) archiveElderDraft(key, { ...valid, full_name: `Tên ${i}` }, store);
  archiveElderDraft(key, { ...valid, full_name: "Tên 7", weight_kg: "65" }, store);
  assert.equal(readElderDraft(key, store).history.length, 5);
  assert.equal(readElderDraft(key, store).history[0].weight_kg, "65");
  const corruptKey = elderDraftKey("corrupt-owner", "group-a");
  store.setItem(corruptKey, "not-json");
  assert.equal(readElderDraft(corruptKey, store).current, null);
  const blocked = { getItem() { throw Error("blocked"); }, setItem() { throw Error("quota"); }, removeItem() { throw Error("blocked"); } };
  const fallbackKey = elderDraftKey("fallback-owner", "group-a");
  saveElderDraft(fallbackKey, valid, blocked);
  assert.equal(readElderDraft(fallbackKey, blocked).current.full_name, valid.full_name);
  clearElderDraft(fallbackKey, blocked);
  assert.equal(readElderDraft(fallbackKey, blocked).current, null);
});
