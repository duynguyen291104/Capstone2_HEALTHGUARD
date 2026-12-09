"use client";

import { useEffect, useState } from "react";
import { useAuth } from "@/components/auth-provider";
import { Button, ErrorNotice, PageHeader } from "@/components/ui";
import { fallguardApi, getErrorMessage } from "@/lib/api";

export function FallGuardPortal({ section, title }: { section: string; title: string }) {
  const { user } = useAuth();
  return <Workspace key={`${user?.id}:${user?.current_group?.care_group_id}:${section}`} section={section} title={title} />;
}

function Workspace({ section, title }: { section: string; title: string }) {
  const [url, setUrl] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);

  useEffect(() => {
    let active = true;
    fallguardApi.openWorkspace(section).then((result) => { if (active) setUrl(result.url); })
      .catch((caught) => { if (active) setError(getErrorMessage(caught)); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [section, retry]);

  return <>
    <PageHeader title={`Giám sát té ngã — ${title}`} description="Thông báo được gửi tới Telegram đã liên kết của chủ nhóm." />
    {error ? <><ErrorNotice message={error} /><Button type="button" onClick={() => { setError(""); setLoading(true); setRetry((value) => value + 1); }}>Thử lại</Button></> : null}
    {url ? <iframe className="ai-portal-frame" title={`FallGuard — ${title}`} src={url} allow="camera; microphone; autoplay; fullscreen" referrerPolicy="no-referrer" /> : loading ? <div className="ai-portal-empty" role="status">Đang mở {title}…</div> : null}
  </>;
}
