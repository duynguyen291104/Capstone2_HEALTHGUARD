import assert from "node:assert/strict";
import { test } from "node:test";
import { loadTs } from "./load-ts.mjs";

function preferences(values = new Map()) {
  return loadTs("lib/medication-preference.ts", { window: { localStorage: {
    getItem: (key) => values.get(key) ?? null,
    setItem: (key, value) => values.set(key, value),
    removeItem: (key) => values.delete(key),
  } } });
}

const elders = [{ id: "trinh" }, { id: "liem" }];

test("returning to medications and reloading keeps Liem instead of the first elder", () => {
  const storage = new Map();
  preferences(storage).rememberMedicationElder("owner", "family", "liem");
  // A new module instance represents a freshly mounted page/browser refresh.
  assert.equal(preferences(storage).restoreMedicationElder("owner", "family", elders), "liem");
});

test("accounts and care groups have independent remembered profiles", () => {
  const { rememberMedicationElder, restoreMedicationElder } = preferences();
  rememberMedicationElder("owner-a", "family-a", "liem");
  assert.equal(restoreMedicationElder("owner-b", "family-a", elders), "trinh");
  assert.equal(restoreMedicationElder("owner-a", "family-b", elders), "trinh");
  assert.equal(restoreMedicationElder("owner-a", "family-a", elders), "liem");
});

test("deleted or inaccessible elders fall back to the permitted list", () => {
  const { rememberMedicationElder, restoreMedicationElder } = preferences();
  rememberMedicationElder("owner", "family", "liem");
  assert.equal(restoreMedicationElder("owner", "family", [{ id: "trinh" }]), "trinh");
  assert.equal(restoreMedicationElder("owner", "family", []), "");
  rememberMedicationElder("owner", "family", "");
  assert.equal(restoreMedicationElder("owner", "family", elders), "trinh");
});

test("blocked browser storage does not prevent viewing medications", () => {
  const api = loadTs("lib/medication-preference.ts", { window: {
    get localStorage() { throw new Error("Storage disabled"); },
  } });
  assert.doesNotThrow(() => api.rememberMedicationElder("owner", "family", "liem"));
  assert.equal(api.restoreMedicationElder("owner", "family", elders), "trinh");
});
