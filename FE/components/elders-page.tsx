"use client";

import { CalendarDays, HeartPulse, Pencil, Phone, Plus, Ruler, Weight } from "lucide-react";
import { useEffect, useState } from "react";
import { useAuth } from "@/components/auth-provider";
import {
  Button,
  EmptyState,
  ErrorNotice,
  Modal,
  PageHeader,
  SkeletonList,
} from "@/components/ui";
import { eldersApi, getErrorMessage } from "@/lib/api";
import type { Elder } from "@/lib/types";
import { ElderForm } from "@/components/elder-form";
import { elderDraftKey } from "@/lib/elder-profile-form";

function birthYear(date: string | null) {
  if (!date) return "Chưa có ngày sinh";
  const year = new Date(date).getFullYear();
  return Number.isNaN(year) ? "Chưa có ngày sinh" : `Sinh năm ${year}`;
}

export function EldersPage() {
  const { user } = useAuth();
  const [elders, setElders] = useState<Elder[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [editing, setEditing] = useState<Elder | "new" | null>(null);
  const [reload, setReload] = useState(0);
  const [formBusy, setFormBusy] = useState(false);
  const isOwner = user?.current_group?.role === "OWNER";

  useEffect(() => {
    let active = true;
    eldersApi.list()
      .then((items) => { if (active) setElders(items); })
      .catch((caught) => { if (active) setError(getErrorMessage(caught)); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [reload]);

  function saved(elder: Elder) {
    setElders((current) => current.some((item) => item.id === elder.id)
      ? current.map((item) => item.id === elder.id ? elder : item)
      : [elder, ...current]);
    setEditing(null);
  }

  return (
    <>
      <PageHeader
        eyebrow="Hồ sơ chăm sóc"
        title="Người được chăm sóc"
        description={isOwner ? "Lưu thông tin nền để cả gia đình phối hợp đúng người, đúng nhu cầu." : "Bạn chỉ thấy những hồ sơ được chủ gia đình phân công."}
        action={isOwner ? <Button onClick={() => setEditing("new")}><Plus size={18} /> Thêm hồ sơ</Button> : undefined}
      />
      {error ? <ErrorNotice message={error} /> : null}
      {loading ? <SkeletonList /> : error && !elders.length ? <Button type="button" onClick={() => { setLoading(true); setError(""); setReload(value => value + 1); }}>Tải lại hồ sơ</Button> : elders.length === 0 ? (
        <EmptyState
          title={isOwner ? "Chưa có hồ sơ nào" : "Bạn chưa được phân công"}
          description={isOwner ? "Thêm bố, mẹ hoặc người thân cần chăm sóc để bắt đầu tạo lịch thuốc." : "Hãy nhờ chủ gia đình phân công một người được chăm sóc cho bạn."}
          action={isOwner ? <Button onClick={() => setEditing("new")}><Plus size={18} /> Thêm người đầu tiên</Button> : undefined}
        />
      ) : (
        <div className="elder-grid">
          {elders.map((elder) => (
            <article className="elder-card" key={elder.id}>
              <div className="elder-card__top">
                <span className="elder-avatar">{elder.full_name.charAt(0).toUpperCase()}</span>
                <div><h2>{elder.full_name}</h2><p>{birthYear(elder.date_of_birth)}</p></div>
                {isOwner ? <button className="icon-button" type="button" aria-label={`Sửa hồ sơ ${elder.full_name}`} onClick={() => setEditing(elder)}><Pencil size={18} /></button> : null}
              </div>
              <div className="elder-card__metrics">
                <span><Ruler size={17} /> {elder.height_cm ? `${elder.height_cm} cm` : "—"}</span>
                <span><Weight size={17} /> {elder.weight_kg ? `${elder.weight_kg} kg` : "—"}</span>
                <span><CalendarDays size={17} /> {elder.mobility_level ? "Đã cập nhật đi lại" : "Chưa có thông tin đi lại"}</span>
              </div>
              <div className="elder-card__section">
                <p><HeartPulse size={16} /> Bệnh đã chẩn đoán</p>
                <div className="tag-list">
                  {elder.diagnosed_conditions?.length ? elder.diagnosed_conditions.map((condition) => <span key={condition}>{condition}</span>) : <em>Chưa khai báo hoặc bạn chưa được cấp quyền xem</em>}
                </div>
              </div>
              <div className="elder-card__contact"><Phone size={17} /><span><small>Liên hệ khẩn cấp</small><strong>{elder.emergency_contact_name || "Chưa khai báo"}{elder.emergency_contact_phone ? ` · ${elder.emergency_contact_phone}` : ""}</strong></span></div>
            </article>
          ))}
        </div>
      )}
      {editing && isOwner ? (
        <Modal dismissible={!formBusy} title={editing === "new" ? "Thêm người được chăm sóc" : "Cập nhật hồ sơ"} description="Điền đầy đủ các mục có dấu *. Bản nháp được giữ lại khi đóng cửa sổ." onClose={() => { if (!formBusy) setEditing(null); }}>
          <ElderForm key={elderDraftKey(user?.id, user?.current_group?.care_group_id, editing === "new" ? "new" : editing.id)} draftKey={elderDraftKey(user?.id, user?.current_group?.care_group_id, editing === "new" ? "new" : editing.id)} elder={editing === "new" ? null : editing} onSaved={saved} onBusyChange={setFormBusy} onClose={() => { if (!formBusy) setEditing(null); }} />
        </Modal>
      ) : null}
    </>
  );
}
