"use client";

import { AlertTriangle, Play, RefreshCw } from "lucide-react";
import { motion } from "motion/react";
import { toast } from "sonner";
import { mutate } from "swr";
import { ago, CountUp, Empty, Eyebrow, Loading, PageHead, Pill, Reveal } from "@/components/bits";
import { Button } from "@/components/ui/button";
import { type Me, send, type Status, useApi } from "@/lib/api";
import { cn } from "@/lib/utils";

function Tile({ label, value, sub, i }: { label: string; value: number | string | null | undefined; sub?: string; i: number }) {
  return (
    <Reveal i={i} className="rounded-2xl border bg-card p-5">
      <Eyebrow>{label}</Eyebrow>
      <div className="mt-2 text-3xl font-semibold tracking-tight">
        {typeof value === "number" ? <CountUp value={value} /> : value ?? "—"}
      </div>
      {sub && <div className="mt-1 text-xs text-muted-foreground">{sub}</div>}
    </Reveal>
  );
}

function Split({ data, colors }: { data: Record<string, number>; colors: Record<string, string> }) {
  const total = Object.values(data).reduce((a, b) => a + b, 0) || 1;
  return (
    <div>
      <div className="flex h-3 overflow-hidden rounded-full bg-muted">
        {Object.entries(data).filter(([, n]) => n).map(([k, n]) => (
          <motion.span key={k} initial={{ width: 0 }} animate={{ width: `${(n / total) * 100}%` }} transition={{ duration: 0.7 }}
            style={{ background: colors[k] ?? "var(--muted-foreground)" }} title={`${k}: ${n}`} />
        ))}
      </div>
      <div className="mt-3 flex flex-wrap gap-x-4 gap-y-1">
        {Object.entries(data).map(([k, n]) => (
          <span key={k} className="inline-flex items-center gap-1.5 text-xs">
            <span className="size-2 rounded-full" style={{ background: colors[k] ?? "var(--muted-foreground)" }} />
            {k.replace("_", " ")} <span className="font-mono tabular text-muted-foreground">{n.toLocaleString()}</span>
          </span>
        ))}
      </div>
    </div>
  );
}

export default function FactoryPage() {
  const { data: me } = useApi<Me>("/api/me");
  const { data: s, error } = useApi<Status>("/api/status", { refreshInterval: 10000 });
  const busy = s?.auto?.running ?? s?.job?.running;
  const run = (job: "sleep" | "ingest") =>
    send<{ status: string }>(`/api/${job}`).then((r) => { toast.success(r.status); mutate("/api/status"); }).catch((e) => toast.error((e as Error).message));
  const clear = () => send("/api/regression/clear").then(() => { toast.success("Cleared."); mutate("/api/status"); }).catch((e) => toast.error((e as Error).message));
  const maxCalls = Math.max(1, ...(s?.llm_usage ?? []).map((u) => u.calls));

  return (
    <>
      <PageHead eyebrow="Factory" title="The machine room" lede="What the factory has read, what it is doing now, and how the curator's model is being used.">
        <div className="mt-5 flex flex-wrap items-center gap-2">
          <Pill tone={busy ? "live" : s?.auto?.enabled ? "lime" : "default"} live={!!busy}>{busy ? `${busy} running` : s?.auto?.enabled ? "automatic" : "manual"}</Pill>
          {s?.auto?.last_ingest_at && <Pill>read {ago(s.auto.last_ingest_at)}</Pill>}
          {s?.auto?.last_sleep_at && <Pill>slept {ago(s.auto.last_sleep_at)}</Pill>}
          {s?.auto?.sleep_due && <Pill tone="warn">sleep due: {s.auto.sleep_due}</Pill>}
          {me?.reviewer && (
            <div className="ml-auto flex gap-2">
              <Button variant="outline" size="sm" disabled={!!busy} onClick={() => run("ingest")}><RefreshCw />Read sources</Button>
              <Button size="sm" disabled={!!busy} onClick={() => run("sleep")}><Play />Curate now</Button>
            </div>
          )}
        </div>
      </PageHead>

      {error ? <Empty>{String(error.message)}</Empty> : !s ? <Loading lines={8} /> : (
        <>
          {s.retention_regression_open && (
            <Reveal className="mb-6 flex items-start gap-3 rounded-2xl border border-rose/40 bg-rose/5 p-4">
              <AlertTriangle className="mt-0.5 size-4 shrink-0 text-rose" />
              <div className="flex-1 text-sm">
                <div className="font-medium">Retention check failed</div>
                <div className="text-muted-foreground">The last rehearsal found knowledge the factory could no longer answer. Automatic changes are paused until someone looks.</div>
              </div>
              {me?.reviewer && <Button variant="outline" size="sm" onClick={clear}>I&apos;ve looked</Button>}
            </Reveal>
          )}
          {(s.auto?.last_error || (s.job?.last?.ok === false && s.job.last.error)) && (
            <Reveal className="mb-6 rounded-2xl border border-amber/40 bg-amber/5 p-4 font-mono text-xs">
              {s.auto?.last_error ?? s.job?.last?.error}
            </Reveal>
          )}

          <div className="mb-8 grid grid-cols-2 gap-3 lg:grid-cols-4">
            <Tile i={0} label="Documents" value={s.documents.live} sub={s.documents.deleted ? `${s.documents.deleted} removed at source` : "live at source"} />
            <Tile i={1} label="Buffer" value={s.buffer_chunks.pending ?? 0} sub={`${(s.auto?.buffer ?? s.buffer_chunks.pending ?? 0).toLocaleString()} waiting for the next sleep`} />
            <Tile i={2} label="Freshness" value={s.freshness_median_hours == null ? "—" : s.freshness_median_hours < 1 ? `${Math.max(1, Math.round(s.freshness_median_hours * 60))} min` : `${s.freshness_median_hours.toFixed(1)} h`} sub="median, source to knowledge" />
            <Tile i={3} label="Rehearsal" value={s.last_rehearsal?.sampled ? `${Math.round(s.last_rehearsal.pass_rate * 100)}%` : "—"}
              sub={s.last_rehearsal?.sampled ? `of ${s.last_rehearsal.sampled} probes still answered` : "no probes checked yet"} />
          </div>

          <div className="mb-8 grid gap-3 lg:grid-cols-2">
            <Reveal className="rounded-2xl border bg-card p-6">
              <Eyebrow className="mb-4">Passages</Eyebrow>
              <Split data={s.buffer_chunks} colors={{ pending: "var(--primary)", consolidated: "var(--lime)", retired: "var(--muted-foreground)" }} />
            </Reveal>
            <Reveal i={1} className="rounded-2xl border bg-card p-6">
              <Eyebrow className="mb-4">Knowledge</Eyebrow>
              <Split data={s.units_by_status} colors={{ active: "var(--lime)", draft: "var(--primary)", superseded: "var(--amber)", archived: "var(--muted-foreground)" }} />
            </Reveal>
          </div>

          <div className="grid gap-3 lg:grid-cols-[1.2fr_1fr]">
            <Reveal className="rounded-2xl border bg-card p-6">
              <Eyebrow className="mb-4">Model use, by stage</Eyebrow>
              {s.llm_usage.length === 0 ? <p className="text-sm text-muted-foreground">No model calls yet.</p> : (
                <ul className="space-y-3">
                  {s.llm_usage.map((u) => (
                    <li key={u.purpose}>
                      <div className="mb-1 flex items-baseline justify-between gap-2 text-sm">
                        <span className="font-medium">{u.purpose}</span>
                        <span className="font-mono text-[11px] text-muted-foreground">
                          {u.calls.toLocaleString()} calls · {u.cached ? `${u.cached} cached · ` : ""}{((u.avg_latency_ms ?? 0) / 1000).toFixed(1)}s avg
                        </span>
                      </div>
                      <div className="h-1.5 overflow-hidden rounded-full bg-muted">
                        <motion.div className="h-full rounded-full bg-primary" initial={{ width: 0 }} animate={{ width: `${(u.calls / maxCalls) * 100}%` }} transition={{ duration: 0.6 }} />
                      </div>
                    </li>
                  ))}
                </ul>
              )}
            </Reveal>
            <Reveal i={1} className="rounded-2xl border bg-card p-6">
              <Eyebrow className="mb-4">Recent sleeps</Eyebrow>
              {s.recent_runs.length === 0 ? <p className="text-sm text-muted-foreground">The curator hasn&apos;t slept yet.</p> : (
                <ul className="space-y-2">
                  {s.recent_runs.map((r) => (
                    <li key={r.id} className="flex items-center gap-3 text-sm">
                      <span className={cn("size-2 rounded-full", ["ok", "done", "completed"].includes(r.status) ? "bg-lime" : r.status === "running" ? "bg-primary live-dot" : "bg-amber")} />
                      <span className="flex-1 font-mono text-xs">{ago(r.started_at)}</span>
                      <span className="font-mono text-[11px] text-muted-foreground">{r.applied ?? 0} applied · {r.pending ?? 0} held</span>
                    </li>
                  ))}
                </ul>
              )}
              {s.knowledge_log.length > 0 && (
                <>
                  <Eyebrow className="mb-3 mt-6">Knowledge repository</Eyebrow>
                  <ul className="space-y-1.5">
                    {s.knowledge_log.map((l) => (
                      <li key={l} className="truncate font-mono text-[11px] text-muted-foreground"><span className="text-primary">{l.slice(0, 7)}</span>{l.slice(7)}</li>
                    ))}
                  </ul>
                </>
              )}
            </Reveal>
          </div>
        </>
      )}
    </>
  );
}
