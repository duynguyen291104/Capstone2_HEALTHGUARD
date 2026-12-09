"use client";

import { BarChart3, Clock3, PhoneCall, ShieldAlert, TrendingUp } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { Button, ErrorNotice, PageHeader } from "@/components/ui";
import { type AnalyticsOverview, fallguardRequest, formatDuration, formatEventTime } from "@/lib/fallguard";

function percentage(value: number, total: number) {
  return total ? Math.max(2, Math.round((value / total) * 100)) : 0;
}

function labelFor(value: string) {
  return ({ HIGH: "Cao", MEDIUM: "Trung bình", LOW: "Thấp", true_fall: "Ngã thật", false_alarm: "Cảnh báo giả", uncertain: "Chưa chắc" } as Record<string, string>)[value] ?? value;
}

export function FallGuardAnalyticsPage() {
  const [hours, setHours] = useState(24);
  const [data, setData] = useState<AnalyticsOverview | null>(null);
  const [eventDetail, setEventDetail] = useState<Record<string, unknown> | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);

  const fetchOverview = useCallback(
    () => fallguardRequest<AnalyticsOverview>(`/v1/analytics/overview?hours=${hours}`),
    [hours],
  );

  useEffect(() => {
    let active = true;
    void fetchOverview().then(
      (overview) => { if (active) { setData(overview); setLoading(false); } },
      (caught: unknown) => { if (active) { setError(caught instanceof Error ? caught.message : "Không tải được dữ liệu phân tích"); setLoading(false); } },
    );
    return () => { active = false; };
  }, [fetchOverview]);

  useEffect(() => {
    const eventId = new URLSearchParams(window.location.search).get("event");
    if (!eventId) return;
    void fallguardRequest<Record<string, unknown>>(`/v1/events/${encodeURIComponent(eventId)}/timeline`)
      .then(setEventDetail)
      .catch((caught) => setError(caught instanceof Error ? caught.message : "Không tải được chi tiết sự kiện"));
  }, []);

  const maxSeries = useMemo(() => Math.max(1, ...(data?.series.map((item) => item.total) ?? [1])), [data]);
  const maxTop = useMemo(() => Math.max(1, ...(data?.top_events.map((item) => Number(item.risk_score) || 0) ?? [1])), [data]);

  return (
    <div className="fallguard-native">
      <PageHeader
        title="Phân tích sự kiện"
        description={data ? `Dữ liệu ${data.window.hours} giờ gần nhất, tổng hợp theo ${data.window.bucket === "day" ? "ngày" : "giờ"}.` : "Số liệu và biểu đồ được tính trực tiếp từ database FallGuard."}
        action={<div className="fallguard-segmented" role="group" aria-label="Khoảng thời gian">{[[24, "24 giờ"], [168, "7 ngày"], [720, "30 ngày"]].map(([value, label]) => <button key={value} type="button" aria-pressed={hours === value} onClick={() => { setLoading(true); setError(""); setHours(Number(value)); }}>{label}</button>)}</div>}
      />
      {error ? <ErrorNotice message={error} /> : null}
      {loading && !data ? <div className="fallguard-loading">Đang tổng hợp số liệu…</div> : null}

      {data ? <>
        <section className="fallguard-kpis fallguard-kpis--six">
          {[
            ["Tổng sự kiện", data.kpis.total, `${hours} giờ qua`],
            ["Nguy cơ cao", data.kpis.high_risk, "Mức HIGH"],
            ["Chưa xác nhận", data.kpis.unacknowledged, "Đang chờ xử lý"],
            ["Cảnh báo giả", data.kpis.false_alarms, `${data.kpis.true_falls} ngã thật`],
            ["Phản hồi TB", formatDuration(data.kpis.avg_response_seconds), `Trung vị ${formatDuration(data.kpis.median_response_seconds)}`],
            ["Điểm rủi ro TB", data.kpis.avg_risk_score ?? "—", "Trên 100"],
          ].map(([label, value, hint]) => <article className="fallguard-card fallguard-kpi" key={label}><small>{label}</small><strong>{value}</strong><span>{hint}</span></article>)}
        </section>

        {eventDetail ? <section className="fallguard-card fallguard-section fallguard-event-detail">
          <div className="fallguard-section__heading"><div><h2>Chi tiết sự kiện</h2><p>{String(eventDetail.event_id ?? new URLSearchParams(window.location.search).get("event") ?? "")}</p></div><Button variant="secondary" onClick={() => { setEventDetail(null); window.history.replaceState(null, "", "/giam-sat/phan-tich"); }}>Đóng</Button></div>
          <pre>{JSON.stringify(eventDetail, null, 2)}</pre>
        </section> : null}

        <div className="fallguard-analytics-grid">
          <section className="fallguard-card fallguard-section fallguard-chart-wide">
            <div className="fallguard-section__heading"><div><h2>Sự kiện theo thời gian</h2><p>Màu thể hiện mức rủi ro của từng khoảng.</p></div><TrendingUp size={20} /></div>
            <div className="fallguard-series" aria-label="Biểu đồ sự kiện theo thời gian">{data.series.map((item) => <div className="fallguard-series__item" key={item.start} title={`${item.label}: ${item.total} sự kiện`}><div className="fallguard-series__bar" style={{ height: `${percentage(item.total, maxSeries)}%` }}><i className="high" style={{ flex: item.HIGH }} /><i className="medium" style={{ flex: item.MEDIUM }} /><i className="low" style={{ flex: item.LOW }} /></div><small>{item.label}</small></div>)}</div>
          </section>
          <section className="fallguard-card fallguard-section">
            <div className="fallguard-section__heading"><div><h2>Phân bố rủi ro</h2><p>Tỷ lệ theo mức nguy cơ.</p></div><ShieldAlert size={20} /></div>
            <div className="fallguard-distribution">{Object.entries(data.risk_distribution).map(([label, value]) => <div key={label}><span>{labelFor(label)} <b>{value}</b></span><div><i className={label.toLowerCase()} style={{ width: `${percentage(value, data.kpis.total)}%` }} /></div></div>)}</div>
          </section>
        </div>

        <div className="fallguard-three-columns">
          <section className="fallguard-card fallguard-section"><div className="fallguard-section__heading"><div><h2>Thời gian phản hồi</h2><p>Từ báo động tới xác nhận.</p></div><Clock3 size={20} /></div><div className="fallguard-horizontal-bars">{data.response_histogram.map((item) => <div key={item.label}><span>{item.label}</span><i style={{ width: `${percentage(item.count, Math.max(1, data.kpis.total))}%` }} /><b>{item.count}</b></div>)}</div></section>
          <section className="fallguard-card fallguard-section"><div className="fallguard-section__heading"><div><h2>Kết luận</h2><p>Phản hồi của người duyệt.</p></div><BarChart3 size={20} /></div><div className="fallguard-distribution">{Object.entries(data.verdicts).map(([label, value]) => <div key={label}><span>{labelFor(label)} <b>{value}</b></span><div><i className={label} style={{ width: `${percentage(value, Math.max(1, data.kpis.acknowledged))}%` }} /></div></div>)}</div></section>
          <section className="fallguard-card fallguard-section"><div className="fallguard-section__heading"><div><h2>Cuộc gọi video</h2><p>Kết quả liên lạc tại nhà.</p></div><PhoneCall size={20} /></div><div className="fallguard-horizontal-bars">{Object.keys(data.calls).length ? Object.entries(data.calls).map(([label, value]) => <div key={label}><span>{label}</span><i style={{ width: `${percentage(value, Math.max(1, Object.values(data.calls).reduce((sum, count) => sum + count, 0)))}%` }} /><b>{value}</b></div>) : <p className="fallguard-muted">Chưa có cuộc gọi nào.</p>}</div></section>
        </div>

        <section className="fallguard-card fallguard-section">
          <div className="fallguard-section__heading"><div><h2>Sự kiện có điểm rủi ro cao nhất</h2><p>Chọn sự kiện để xem timeline chi tiết.</p></div></div>
          {data.top_events.length ? <div className="fallguard-top-events">{data.top_events.map((item) => <button key={item.event_id} onClick={() => void fallguardRequest<Record<string, unknown>>(`/v1/events/${encodeURIComponent(item.event_id)}/timeline`).then(setEventDetail)}><span><strong>{item.event_id}</strong><small>{formatEventTime(item.created_at)} · {item.camera_id ?? "—"}</small></span><i style={{ width: `${percentage(Number(item.risk_score) || 0, maxTop)}%` }} /><b>{Math.round(Number(item.risk_score) || 0)}/100</b></button>)}</div> : <div className="fallguard-empty"><BarChart3 size={28} /><strong>Chưa có sự kiện</strong><p>Biểu đồ sẽ xuất hiện khi có dữ liệu giám sát.</p></div>}
        </section>
      </> : null}
    </div>
  );
}
