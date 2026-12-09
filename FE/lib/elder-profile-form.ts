import { isCalendarDate } from "@/lib/workflow";

export const EMPTY_ELDER_FORM = {
  full_name: "", date_of_birth: "", sex: "", height_cm: "", weight_kg: "",
  mobility_level: "", sleep_habits: "", emergency_contact_name: "", emergency_contact_phone: "",
};
export type ElderFormValues = typeof EMPTY_ELDER_FORM;
export type ElderFormErrors = Partial<Record<keyof ElderFormValues, string>>;

export function validateElderForm(values: ElderFormValues, today: string): ElderFormErrors {
  const errors: ElderFormErrors = {};
  if (!values.full_name.trim()) errors.full_name = "Hãy nhập họ và tên.";
  else if (values.full_name.trim().length > 150) errors.full_name = "Họ và tên tối đa 150 ký tự.";
  if (!values.date_of_birth) errors.date_of_birth = "Hãy nhập ngày sinh.";
  else if (!isCalendarDate(values.date_of_birth) || values.date_of_birth > today) errors.date_of_birth = "Ngày sinh phải hợp lệ và không ở tương lai.";
  if (!["MALE", "FEMALE", "OTHER"].includes(values.sex)) errors.sex = "Hãy chọn giới tính.";
  if (!["INDEPENDENT", "NEEDS_ASSISTANCE", "WHEELCHAIR", "BEDRIDDEN"].includes(values.mobility_level)) errors.mobility_level = "Hãy chọn khả năng đi lại.";
  for (const [field, label, minimum, maximum] of [
    ["height_cm", "Chiều cao", 30, 250], ["weight_kg", "Cân nặng", 1, 400],
  ] as const) {
    const text = values[field].trim();
    if (!text) errors[field] = `Hãy nhập ${label.toLowerCase()}.`;
    else if (!/^\d+(\.\d{1,2})?$/.test(text) || Number(text) < minimum || Number(text) > maximum) errors[field] = `${label} phải từ ${minimum} đến ${maximum}, tối đa 2 số thập phân.`;
  }
  if (!values.sleep_habits.trim()) errors.sleep_habits = "Hãy nhập thói quen ngủ.";
  else if (values.sleep_habits.trim().length > 2000) errors.sleep_habits = "Thói quen ngủ tối đa 2.000 ký tự.";
  if (!values.emergency_contact_name.trim()) errors.emergency_contact_name = "Hãy nhập người liên hệ khẩn cấp.";
  else if (values.emergency_contact_name.trim().length > 150) errors.emergency_contact_name = "Tên người liên hệ tối đa 150 ký tự.";
  if (!/^0[0-9]{9}$/.test(values.emergency_contact_phone.trim())) errors.emergency_contact_phone = "Nhập đúng 10 chữ số, bắt đầu bằng 0 (ví dụ: 0912345678).";
  return errors;
}

type DraftRecord = { current: ElderFormValues | null; history: ElderFormValues[] };
type DraftStorage = Pick<Storage, "getItem" | "setItem" | "removeItem">;
const memory = new Map<string, DraftRecord>();
const emptyRecord = (): DraftRecord => ({ current: null, history: [] });

export function elderDraftKey(userId?: string, groupId?: string, profile = "new"): string | null {
  if (!userId || !groupId) return null;
  return `healthguard:elder-draft:v1:${encodeURIComponent(userId)}:${encodeURIComponent(groupId)}:${encodeURIComponent(profile)}`;
}

function browserStorage(): DraftStorage | null {
  try { return typeof window === "undefined" ? null : window.localStorage; }
  catch { return null; }
}

function cleanValues(value: unknown): ElderFormValues | null {
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const record = value as Record<string, unknown>;
  if (Object.keys(EMPTY_ELDER_FORM).some((field) => typeof record[field] !== "string")) return null;
  return Object.fromEntries(Object.keys(EMPTY_ELDER_FORM).map((field) => [field, (record[field] as string).slice(0, 2000)])) as ElderFormValues;
}

export function readElderDraft(key: string | null, storage: DraftStorage | null = browserStorage()): DraftRecord {
  if (!key) return emptyRecord();
  let value: unknown;
  try { value = storage ? JSON.parse(storage.getItem(key) ?? "null") : memory.get(key); }
  catch { value = memory.get(key); }
  if (!value || typeof value !== "object") return emptyRecord();
  const record = value as Partial<DraftRecord>;
  return { current: cleanValues(record.current), history: Array.isArray(record.history) ? record.history.map(cleanValues).filter((item): item is ElderFormValues => item !== null).slice(0, 5) : [] };
}

function persist(key: string, record: DraftRecord, storage: DraftStorage | null) {
  memory.set(key, record);
  try { storage?.setItem(key, JSON.stringify(record)); } catch { /* Keep the draft in this tab if storage is unavailable. */ }
}

export function saveElderDraft(key: string | null, values: ElderFormValues, storage: DraftStorage | null = browserStorage()) {
  if (!key) return;
  const record = readElderDraft(key, storage);
  persist(key, { ...record, current: { ...values } }, storage);
}

export function archiveElderDraft(key: string | null, values: ElderFormValues, storage: DraftStorage | null = browserStorage()) {
  if (!key || !values.full_name.trim()) return;
  const record = readElderDraft(key, storage);
  const same = (entry: ElderFormValues) => entry.full_name.trim().toLocaleLowerCase("vi") === values.full_name.trim().toLocaleLowerCase("vi") && entry.date_of_birth === values.date_of_birth;
  persist(key, { current: { ...values }, history: [{ ...values }, ...record.history.filter((entry) => !same(entry))].slice(0, 5) }, storage);
}

export function clearElderDraft(key: string | null, storage: DraftStorage | null = browserStorage()) {
  if (!key) return;
  memory.delete(key);
  try { storage?.removeItem(key); } catch { /* Form remains usable without storage. */ }
}
