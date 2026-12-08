"use client";

import { useEffect, useState } from "react";
import { useAuth } from "@/components/auth-provider";
import { Button, ErrorNotice, PageHeader, SelectField } from "@/components/ui";
import { eldersApi, fallguardApi, getErrorMessage } from "@/lib/api";
import type { Elder } from "@/lib/types";

export function FallGuardPortal({ section, title }: { section: string; title: string }) {
  const { user } = useAuth();
  return <Workspace key={`${user?.id}:${user?.current_group?.care_group_id}:${section}`} section={section} title={title} />;
}

function Workspace({ section, title }: { section: string; title: string }) {
  const [elders, setElders] = useState<Elder[]>([]);
  const [elderId, setElderId] = useState("");
  const [url, setUrl] = useState("");
  const [loading, setLoading] = useState(true);
  const [opening, setOpening] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    let active = true;
    eldersApi.list().then((items) => { if (active) setElders(items.filter((item) => item.is_active)); })
      .catch((caught) => { if (active) setError(getErrorMessage(caught)); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, []);

  async function open() {
    if (!elderId || opening) return;
    setOpening(true); setError(""); setUrl("");
    try { setUrl((await fallguardApi.createLink(elderId, section)).url); }
    catch (caught) { setError(getErrorMessage(caught)); }
    finally { setOpening(false); }
  }

  return <>
    <PageHeader title={`Giám sát té ngã — ${title}`} description="Chọn hồ sơ được theo dõi. Thông báo được gửi tới Telegram đã liên kết của chủ nhóm." />
    {error ? <ErrorNotice message={error} /> : null}
    <section className="ai-portal-controls">
      <SelectField id="ai-elder" label="Người được chăm sóc" value={elderId} onChange={(event) => { setElderId(event.target.value); setUrl(""); }} disabled={loading || opening}>
        <option value="">{loading ? "Đang tải hồ sơ…" : "Chọn hồ sơ"}</option>
        {elders.map((elder) => <option key={elder.id} value={elder.id}>{elder.full_name}</option>)}
      </SelectField>
      <Button type="button" loading={opening} disabled={!elderId || loading} onClick={open}>Mở {title}</Button>
      <p className="field__hint">Dừng phiên camera đang chạy trước khi đổi hồ sơ theo dõi.</p>
    </section>
    {url ? <iframe className="ai-portal-frame" title={`FallGuard — ${title}`} src={url} allow="camera; microphone; autoplay; fullscreen" referrerPolicy="no-referrer" /> : <div className="ai-portal-empty">Chọn hồ sơ và nhấn mở để sử dụng {title}.</div>}
  </>;
}
