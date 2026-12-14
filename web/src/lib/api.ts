"use client";

import useSWR, { type SWRConfiguration } from "swr";

/** The factory's API, as the signed-in person (cookie) or with a saved key. */
export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

let signInChecked: Promise<{ login: string | null }> | null = null;
function authInfo() {
  signInChecked ??= fetch("/api/auth")
    .then((r) => (r.ok ? r.json() : { login: null }))
    .catch(() => ({ login: null }));
  return signInChecked;
}

function key(): string | null {
  try {
    return localStorage.getItem("distill-token");
  } catch {
    return null;
  }
}

export async function api<T = unknown>(path: string, init: RequestInit = {}): Promise<T> {
  const headers: Record<string, string> = { "Content-Type": "application/json", "X-Distill": "1" };
  const k = key();
  if (k) headers.Authorization = `Bearer ${k}`;
  const r = await fetch(path, { ...init, headers: { ...headers, ...(init.headers as object) }, credentials: "same-origin" });
  if (r.status === 401) {
    const a = await authInfo();
    if (a.login && !k) {
      // Sign in with your account; come back here afterwards.
      // eslint-disable-next-line @next/next/no-location-assign-relative-destination -- the factory's sign-in route, not a page of this app
      window.location.href = `${a.login}?next=${encodeURIComponent(window.location.pathname + window.location.search)}`;
      return new Promise<T>(() => {});
    }
    const t = window.prompt(k ? "That key was refused. API key for distill:" : "API key for distill:");
    if (t) {
      try { localStorage.setItem("distill-token", t); } catch { /* private window */ }
      return api<T>(path, init);
    }
  }
  const text = await r.text();
  const body = (() => { try { return text ? JSON.parse(text) : null; } catch { return text; } })();
  if (!r.ok) throw new ApiError(r.status, (body && typeof body === "object" && "detail" in body ? String(body.detail) : "") || r.statusText);
  return body as T;
}

export const send = <T = unknown>(path: string, body?: unknown, method = "POST") =>
  api<T>(path, { method, body: JSON.stringify(body ?? {}) });

/** Live data: cached, revalidated on focus, optionally polled. */
export function useApi<T>(path: string | null, opts: SWRConfiguration = {}) {
  return useSWR<T>(path, (p: string) => api<T>(p), { revalidateOnFocus: true, ...opts });
}

// -- shapes of the factory's API (the parts the UI reads) ------------------------------------

export type Me = { name: string; groups: string[]; reviewer: boolean; org: string };
export type Steward = { owner: string | null; fresh_since: string; due: string | null; stale: boolean };
export type Source = { uri: string; title: string; quote: string; timestamp: string | null; connector: string; author: string | null };
export type Unit = {
  id: string; kind: string; title: string; body: string; topics: string[]; sources: Source[];
  status: string; version: number; confidence: number; acl: string[]; owner: string | null;
  generated_by: string | null; verified_by: string | null; last_verified: string | null;
  created_at: string; updated_at: string; superseded_by: string | null; steward?: Steward;
};
export type UnitPage = Unit & { history: Unit[]; commits: { commit: string; date: string; message: string }[] };
export type Summary = { id: string; kind: string; title: string; topics: string[]; summary: string; owner: string | null; updated: string; stale?: boolean };
export type Topic = { topic: string; units: number; kinds: Record<string, number>; updated: string; stale: number; has_brief: boolean };
export type Signal = { id: string; kind: string; text: string; suggested_update: string | null; reporter: string; created_at: string; unit_id: string | null };
export type Auto = {
  enabled: boolean; running?: string | null; last_ingest_at?: string | null; last_sleep_at?: string | null;
  next_nightly_sleep?: string | null; sleep_due?: string | null; buffer?: number; last_error?: string | null;
};
export type Inbox = {
  review: number; review_by_op: Record<string, number>; reports: Signal[]; gaps: Signal[]; stale: number;
  automatic: { id: string; op: string; at: string | null; rationale: string; unit: Unit | null }[]; auto: Auto;
};
export type Pending = { n: number; id: string; op: string; title: string; why: string; confidence: number; source: string; created: string };
export type ChangeView = {
  id: string; op: string; status: string; why: string; confidence: number; needs_review: boolean;
  proposed: { id: string; title: string; body: string; kind: string; sources: { title: string; uri: string; author: string | null; connector: string; quote: string }[] } | null;
  current: { id: string; title: string; body: string }[];
};
export type Status = {
  org: string;
  units_by_status: Record<string, number>; active_units_by_kind: Record<string, number>;
  buffer_chunks: Record<string, number>; documents: { live: number; deleted: number };
  review_queue: { total: number; contradictions: number; supersessions: number; archive_proposals: number; from_flags: number };
  open_signals: Record<string, number>; retention_regression_open: string | null;
  freshness_median_hours: number | null;
  answers: { n?: number; answered_rate?: number | null; avg_latency_ms?: number | null; brief_rate?: number | null };
  recent_runs: { id: string; started_at: string; status: string; applied: number | null; pending: number | null }[];
  llm_usage: { purpose: string; calls: number; cached: number; prompt_tokens: number; completion_tokens: number; avg_latency_ms: number }[];
  knowledge_log: string[];
  evals: ({ kind: string; ts: string } & Record<string, unknown>)[];
  job: { running: string | null; last: { job?: string; ok?: boolean; error?: string } | null };
  auto: Auto; last_rehearsal: { sampled: number; pass_rate: number } | null;
};
export type GraphData = {
  nodes: { id: string; type: "unit" | "topic" | "source" | "person"; label: string; kind?: string; stale?: boolean; uses?: number; weight?: number; connector?: string }[];
  edges: { source: string; target: string; kind: string }[];
  counts: Record<string, number>;
};
export type TraceEvent = { at: string | null; stage: string; title: string; detail?: string; by?: string | null; confidence?: number; held?: boolean };
export type Trace = { unit: { id: string; title: string }; events: TraceEvent[]; usage: { by: string; how: string; n: number; last: string }[] };
export type Session = { id: string; title: string; agent: string | null; session: string | null; received: string; status: string;
  learned: { change: string; op: string; status: string; title: string; unit: string }[] };
export type Caller = { name: string; calls: number; actions: Record<string, number>; questions: number; answered: number; flags: number; unanswered: number; last_seen: string | null };
