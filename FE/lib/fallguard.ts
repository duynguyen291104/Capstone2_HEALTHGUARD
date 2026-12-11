import { storedGroupId } from "@/lib/api";

export const FALLGUARD_API = "/api/fallguard";

export type FallGuardHealth = {
  status: "ok" | "degraded";
  service: string;
  version: string;
  model_ready: boolean;
  fallback_model: boolean;
  database: string;
  database_backend: string | null;
};

export type FallGuardMetrics = {
  total_events: number;
  high_risk: number;
  recovered: number;
  false_alarms: number;
  average_inactive_seconds: number;
  model_version: string;
  fallback_model: boolean;
};

export type FallGuardEvent = {
  event_id: string;
  camera_id?: string | null;
  person_id?: string | null;
  state?: string;
  risk_level?: string;
  risk_score?: number | null;
  fall_probability?: number | null;
  inactive_seconds?: number | null;
  self_recovery?: boolean;
  evidence?: string[];
  created_at?: string;
  updated_at?: string;
  acknowledged?: boolean;
  ack_status?: string | null;
  ack_by?: string | null;
  [key: string]: unknown;
};

export type EventList = {
  items: FallGuardEvent[];
  total: number;
  limit: number;
  offset: number;
};

export type LiveSources = {
  cameras: number[];
  videos: Array<{ name: string; path: string }>;
  allow_network_sources: boolean;
};

export type LiveStatus = {
  session: Record<string, unknown> & { state?: string; running?: boolean };
  escalations: Array<Record<string, unknown>>;
  latest?: Record<string, unknown> | null;
  history?: Array<Record<string, unknown>>;
  alerts?: FallGuardEvent[];
};

export type AnalyticsOverview = {
  window: { since: string; until: string; bucket: "hour" | "day"; hours: number };
  kpis: {
    total: number;
    high_risk: number;
    unacknowledged: number;
    acknowledged: number;
    false_alarms: number;
    true_falls: number;
    recovered: number;
    avg_response_seconds: number | null;
    median_response_seconds: number | null;
    avg_risk_score: number | null;
  };
  series: Array<{ start: string; label: string; total: number; HIGH: number; MEDIUM: number; LOW: number }>;
  risk_distribution: Record<"HIGH" | "MEDIUM" | "LOW", number>;
  response_histogram: Array<{ label: string; count: number }>;
  verdicts: Record<"true_fall" | "false_alarm" | "uncertain", number>;
  calls: Record<string, number>;
  top_events: FallGuardEvent[];
  busiest_bucket: { label: string; count: number } | null;
  unacknowledged_events: FallGuardEvent[];
};

export type ChatReply = {
  text: string;
  intent: string;
  language: "vi" | "en";
  events: Array<FallGuardEvent & { time?: string; url?: string; waiting?: string }>;
  links: Array<{ label: string; url: string }>;
  chart: Record<string, unknown> | null;
  suggestions: string[];
  context_event_id: string | null;
};

export class FallGuardError extends Error {
  constructor(message: string, public status: number) {
    super(message);
    this.name = "FallGuardError";
  }
}

export async function fallguardRequest<T>(path: string, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers);
  const groupId = storedGroupId();
  if (groupId) headers.set("X-Care-Group-ID", groupId);
  if (options.body && !(options.body instanceof FormData) && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  const response = await fetch(`${FALLGUARD_API}${path}`, {
    ...options,
    headers,
    cache: "no-store",
  });
  const payload = await response.json().catch(() => null) as { detail?: string } | null;
  if (!response.ok) {
    throw new FallGuardError(payload?.detail ?? `FallGuard trả về HTTP ${response.status}`, response.status);
  }
  return payload as T;
}

export function fallguardMedia(path: string) {
  if (!path) return "";
  const target = path.startsWith("/api/fallguard/") ? path : `${FALLGUARD_API}${path.startsWith("/") ? path : `/${path}`}`;
  const groupId = storedGroupId();
  return groupId ? `${target}${target.includes("?") ? "&" : "?"}group_id=${encodeURIComponent(groupId)}` : target;
}

export function fallguardWebSocket(path: string) {
  const configured = process.env.NEXT_PUBLIC_FALLGUARD_URL ?? "http://127.0.0.1:8002";
  const base = configured.replace(/^http/, "ws").replace(/\/$/, "");
  const url = new URL(`${base}${path}`);
  if (typeof window !== "undefined") {
    // Keep the session cookie on the same hostname, even across local ports.
    if (["localhost", "127.0.0.1", "::1"].includes(url.hostname)) url.hostname = window.location.hostname;
  }
  const groupId = storedGroupId();
  if (groupId) url.searchParams.set("group_id", groupId);
  return url.toString();
}

export function formatDuration(seconds: number | null | undefined) {
  if (seconds == null) return "—";
  if (seconds < 60) return `${Math.round(seconds)} giây`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)} phút ${Math.round(seconds % 60)} giây`;
  return `${Math.floor(seconds / 3600)} giờ ${Math.round((seconds % 3600) / 60)} phút`;
}

export function formatEventTime(value: string | undefined) {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString("vi-VN");
}
