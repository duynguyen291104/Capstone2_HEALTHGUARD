"use client";

import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { Button, ErrorNotice, Field, SelectField, TextareaField } from "@/components/ui";
import { eldersApi, getErrorMessage } from "@/lib/api";
import type { Elder } from "@/lib/types";
import {
  EMPTY_ELDER_FORM, archiveElderDraft, clearElderDraft, readElderDraft, saveElderDraft,
  validateElderForm, type ElderFormErrors, type ElderFormValues,
} from "@/lib/elder-profile-form";

function toForm(elder?: Elder | null): ElderFormValues {
  if (!elder) return { ...EMPTY_ELDER_FORM };
  return {
    full_name: elder.full_name, date_of_birth: elder.date_of_birth ?? "",
    sex: elder.sex === "UNDISCLOSED" ? "" : elder.sex ?? "",
    height_cm: elder.height_cm?.toString() ?? "", weight_kg: elder.weight_kg?.toString() ?? "",
    mobility_level: elder.mobility_level ?? "", sleep_habits: elder.sleep_habits ?? "",
    emergency_contact_name: elder.emergency_contact_name ?? "", emergency_contact_phone: elder.emergency_contact_phone ?? "",
  };
}

export function ElderForm({ elder, draftKey, onSaved, onClose, onBusyChange }: {
  elder?: Elder | null; draftKey: string | null; onSaved: (elder: Elder) => void;
  onClose: () => void; onBusyChange: (busy: boolean) => void;
}) {
  const [initialDraft] = useState(() => readElderDraft(draftKey));
  const [values, setValues] = useState<ElderFormValues>(() => initialDraft.current ?? toForm(elder));
  const [errors, setErrors] = useState<ElderFormErrors>({});
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const [attempted, setAttempted] = useState(false);
  const [suggesting, setSuggesting] = useState(false);
  const [activeSuggestion, setActiveSuggestion] = useState(-1);
  const [draftNotice, setDraftNotice] = useState(Boolean(initialDraft.current));
  const [draftHistory, setDraftHistory] = useState(() => initialDraft.current?.full_name.trim()
    ? [initialDraft.current, ...initialDraft.history.filter((entry) => entry.full_name !== initialDraft.current?.full_name || entry.date_of_birth !== initialDraft.current?.date_of_birth)].slice(0, 5)
    : initialDraft.history);
  const [dirty, setDirty] = useState(false);
  const latest = useRef({ values, dirty: false });
  const formRef = useRef<HTMLFormElement>(null);
  const suggestionId = useId();
  const today = new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Ho_Chi_Minh" }).format(new Date());
  const suggestions = draftHistory.filter((entry) => entry.full_name.toLocaleLowerCase("vi").includes(values.full_name.trim().toLocaleLowerCase("vi")));

  useLayoutEffect(() => { latest.current = { values, dirty }; }, [values, dirty]);
  useEffect(() => () => {
    if (latest.current.dirty) archiveElderDraft(draftKey, latest.current.values);
  }, [draftKey]);

  function change(next: ElderFormValues) {
    setDirty(true);
    setValues(next);
    saveElderDraft(draftKey, next);
    if (attempted) setErrors(validateElderForm(next, today));
  }

  function update(name: keyof ElderFormValues, value: string) {
    change({ ...values, [name]: value });
    if (name === "full_name") { setSuggesting(true); setActiveSuggestion(-1); }
  }

  function field(name: keyof ElderFormValues) {
    return {
      name, id: `elder-${name}`, value: values[name], error: errors[name], disabled: saving, required: true,
      onChange: (event: React.ChangeEvent<HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement>) => update(name, event.target.value),
      onBlur: () => setErrors((current) => ({ ...current, [name]: validateElderForm(values, today)[name] })),
    };
  }

  function chooseSuggestion(index: number) {
    const entry = suggestions[index];
    if (!entry) return;
    change({ ...entry });
    setSuggesting(false);
    setActiveSuggestion(-1);
    setDraftNotice(true);
  }

  function discard() {
    clearElderDraft(draftKey);
    latest.current.dirty = false;
    setDirty(false);
    const next = toForm(elder);
    setValues(next);
    setErrors({}); setError(""); setAttempted(false); setSuggesting(false); setDraftNotice(false);
    setDraftHistory([]);
  }

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    if (saving) return;
    const invalid = validateElderForm(values, today);
    setErrors(invalid);
    setAttempted(true);
    setSuggesting(false);
    if (Object.keys(invalid).length) {
      setError("Vui lòng điền đầy đủ và sửa các ô được đánh dấu đỏ trước khi lưu hồ sơ.");
      formRef.current?.querySelector<HTMLElement>(`[name="${Object.keys(invalid)[0]}"]`)?.focus();
      return;
    }
    setSaving(true); onBusyChange(true); setError("");
    const body = {
      full_name: values.full_name.trim(), date_of_birth: values.date_of_birth, sex: values.sex,
      height_cm: Number(values.height_cm), weight_kg: Number(values.weight_kg), mobility_level: values.mobility_level,
      sleep_habits: values.sleep_habits.trim(), emergency_contact_name: values.emergency_contact_name.trim(),
      emergency_contact_phone: values.emergency_contact_phone.trim(),
    };
    try {
      const saved = elder ? await eldersApi.update(elder.id, body) : await eldersApi.create(body);
      latest.current.dirty = false;
      setDirty(false);
      clearElderDraft(draftKey);
      onSaved(saved);
    } catch (caught) { setError(getErrorMessage(caught)); }
    finally { setSaving(false); onBusyChange(false); }
  }

  return <form ref={formRef} className="form-grid" onSubmit={submit} noValidate autoComplete="off">
    {error ? <div className="form-grid__full"><ErrorNotice message={error} /></div> : null}
    <div className="form-grid__full elder-draft-notice">
      <p className="field__hint">{draftNotice ? "Đã khôi phục bản nháp chưa lưu. " : ""}Đóng bằng X hoặc Hủy sẽ giữ bản nháp trên trình duyệt này để bạn nhập tiếp.</p>
      <Button type="button" variant="ghost" disabled={saving} onClick={discard}>Xóa bản nháp</Button>
    </div>
    <div className="elder-name-field">
      <Field {...field("full_name")} label="Họ và tên *" maxLength={150} role="combobox" aria-autocomplete="list"
        aria-expanded={suggesting && suggestions.length > 0} aria-controls={suggestionId}
        aria-activedescendant={suggesting && activeSuggestion >= 0 ? `${suggestionId}-${activeSuggestion}` : undefined}
        onFocus={() => setSuggesting(true)}
        onBlur={() => { field("full_name").onBlur(); setSuggesting(false); }}
        onKeyDown={(event) => {
          if (event.key === "Escape" && suggesting && suggestions.length) { event.stopPropagation(); setSuggesting(false); }
          if ((event.key === "ArrowDown" || event.key === "ArrowUp") && suggestions.length) {
            event.preventDefault(); setSuggesting(true);
            setActiveSuggestion((current) => event.key === "ArrowDown" ? (current + 1) % suggestions.length : (current <= 0 ? suggestions.length - 1 : current - 1));
          }
          if (event.key === "Enter" && suggesting && activeSuggestion >= 0) { event.preventDefault(); chooseSuggestion(activeSuggestion); }
        }} />
      {suggesting && suggestions.length ? <div className="elder-name-suggestions" id={suggestionId} role="listbox" aria-label="Bản nháp hồ sơ đã nhập">
        {suggestions.map((entry, index) => <button key={`${entry.full_name}:${entry.date_of_birth}`} type="button" role="option" tabIndex={-1}
          id={`${suggestionId}-${index}`} aria-selected={index === activeSuggestion}
          onMouseDown={(event) => event.preventDefault()} onClick={() => chooseSuggestion(index)}>
          <strong>{entry.full_name}</strong>{entry.date_of_birth ? <span>{entry.date_of_birth}</span> : null}
        </button>)}
      </div> : null}
    </div>
    <Field {...field("date_of_birth")} label="Ngày sinh *" type="date" max={today} />
    <SelectField {...field("sex")} label="Giới tính *">
      <option value="">Chọn giới tính</option><option value="MALE">Nam</option><option value="FEMALE">Nữ</option><option value="OTHER">Khác</option>
    </SelectField>
    <SelectField {...field("mobility_level")} label="Khả năng đi lại *">
      <option value="">Chọn khả năng đi lại</option><option value="INDEPENDENT">Tự đi lại</option><option value="NEEDS_ASSISTANCE">Cần người hỗ trợ</option><option value="WHEELCHAIR">Dùng xe lăn</option><option value="BEDRIDDEN">Nằm tại giường</option>
    </SelectField>
    <Field {...field("height_cm")} label="Chiều cao (cm) *" type="number" min="30" max="250" step="0.01" />
    <Field {...field("weight_kg")} label="Cân nặng (kg) *" type="number" min="1" max="400" step="0.01" />
    <TextareaField {...field("sleep_habits")} label="Thói quen ngủ *" maxLength={2000} />
    <div className="field-pair">
      <Field {...field("emergency_contact_name")} label="Người liên hệ khẩn cấp *" maxLength={150} />
      <Field {...field("emergency_contact_phone")} label="Số điện thoại khẩn cấp *" type="tel" inputMode="numeric" pattern="0[0-9]{9}" maxLength={30} placeholder="0912345678" />
    </div>
    <div className="form-actions form-grid__full">
      <Button type="button" variant="secondary" disabled={saving} onClick={onClose}>Hủy</Button>
      <Button type="submit" loading={saving}>{elder ? "Lưu thay đổi" : "Thêm hồ sơ"}</Button>
    </div>
  </form>;
}
