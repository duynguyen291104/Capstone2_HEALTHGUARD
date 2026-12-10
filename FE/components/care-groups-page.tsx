"use client";

import { useState } from "react";
import { useAuth } from "@/components/auth-provider";
import { GroupEntryForms } from "@/components/group-entry-forms";
import { Button, ErrorNotice, Modal, PageHeader, SelectField } from "@/components/ui";
import { ApiError, careApi, getErrorMessage } from "@/lib/api";
import type { Membership } from "@/lib/types";

export function CareGroupsPage() {
  const { user, selectGroup, refresh } = useAuth();
  const [leaving, setLeaving] = useState<Membership | null>(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const currentGroup = user?.current_group;

  async function leaveGroup() {
    if (!leaving || pending) return;
    setPending(true);
    setError("");
    try {
      await careApi.leaveGroup(leaving.care_group_id);
      setLeaving(null);
      await refresh();
    } catch (caught) {
      setError(getErrorMessage(caught));
      if (caught instanceof ApiError && ["NETWORK_ERROR", "NOT_FOUND"].includes(caught.code)) {
        await refresh().catch(() => {});
      }
    } finally {
      setPending(false);
    }
  }

  return <>
    <PageHeader title="Nhóm chăm sóc" description="Chọn nhóm để mở hồ sơ và lịch thuốc của gia đình đó." />
    <div className="settings-layout">
      <div className="settings-stack">
        <section className="settings-card">
          <h2>Nhóm của bạn</h2>
          {error && !leaving && <ErrorNotice message={error} />}
          <SelectField label="Nhóm đang mở" name="active_group" value={currentGroup?.care_group_id ?? ""}
            onChange={(event) => selectGroup(event.target.value)}>
            {user?.groups.map((group) => (
              <option key={group.care_group_id} value={group.care_group_id}>
                {group.care_group_name} · {group.role === "OWNER" ? "Chủ nhóm" : "Người chăm sóc"}
              </option>
            ))}
          </SelectField>
          {currentGroup?.role === "CAREGIVER" && (
            <Button type="button" variant="danger" onClick={() => { setError(""); setLeaving(currentGroup); }}>
              Rời nhóm này
            </Button>
          )}
        </section>
      </div>
      <GroupEntryForms />
    </div>
    {leaving && (
      <Modal title="Rời nhóm chăm sóc" description={leaving.care_group_name}
        dismissible={!pending} onClose={() => setLeaving(null)}>
        <div className="form-stack">
          {error && <ErrorNotice message={error} />}
          <p>Bạn sẽ mất quyền truy cập nhóm này. Các lịch thuốc đang giao cho bạn sẽ chờ chủ nhóm phân công lại. Lịch sử xác nhận vẫn được lưu.</p>
          <div className="settings-actions">
            <Button type="button" variant="secondary" disabled={pending} onClick={() => setLeaving(null)}>Hủy</Button>
            <Button type="button" variant="danger" loading={pending} onClick={() => void leaveGroup()}>Xác nhận rời nhóm</Button>
          </div>
        </div>
      </Modal>
    )}
  </>;
}
