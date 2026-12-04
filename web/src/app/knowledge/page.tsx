"use client";

import { Search, Sparkles } from "lucide-react";
import { motion } from "motion/react";
import Link from "next/link";
import { useMemo, useState } from "react";
import { Empty, Kind, Loading, PageHead } from "@/components/bits";
import { type Topic, useApi } from "@/lib/api";

const KINDS = ["fact", "procedure", "data_access", "decision", "glossary"];

export default function Topics() {
  const { data, error } = useApi<Topic[]>("/api/topics");
  const [q, setQ] = useState("");
  const shown = useMemo(() => (data ?? []).filter((t) => t.topic.toLowerCase().includes(q.toLowerCase())), [data, q]);
  const max = Math.max(1, ...(data ?? []).map((t) => t.units));

  return (
    <>
      <PageHead eyebrow="Knowledge" title="Topics" lede="Everything the curator has distilled, grouped the way people ask about it. Topics with a brief have an overnight summary that agents read first." />
      <div className="mb-6 flex items-center gap-2 rounded-xl border bg-card px-3 focus-within:border-primary/50">
        <Search className="size-4 text-muted-foreground" />
        <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Filter topics" className="h-10 flex-1 bg-transparent text-sm outline-none" />
        {data && <span className="font-mono text-[11px] text-muted-foreground">{shown.length} / {data.length}</span>}
      </div>
      {error ? <Empty>{String(error.message)}</Empty> : !data ? <Loading lines={6} /> : shown.length === 0 ? <Empty>No topics yet.</Empty> : (
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {shown.map((t, i) => (
            <motion.div key={t.topic} initial={{ opacity: 0, y: 12 }} animate={{ opacity: 1, y: 0 }} transition={{ delay: Math.min(i, 18) * 0.025 }}>
              <Link href={`/topic/?t=${encodeURIComponent(t.topic)}`}
                className="group block h-full rounded-2xl border bg-card p-5 transition hover:-translate-y-0.5 hover:border-primary/40 hover:shadow-lg hover:shadow-primary/5">
                <div className="flex items-start justify-between gap-3">
                  <h3 className="text-base font-semibold tracking-tight group-hover:text-primary">{t.topic}</h3>
                  {t.has_brief && <span className="inline-flex shrink-0 items-center gap-1 rounded-full bg-primary/10 px-2 py-0.5 text-[10.5px] font-medium text-primary"><Sparkles className="size-3" />brief</span>}
                </div>
                <div className="mt-4 flex h-1.5 overflow-hidden rounded-full bg-muted" style={{ width: `${Math.max(12, (t.units / max) * 100)}%` }}>
                  {KINDS.filter((k) => t.kinds[k]).map((k) => (
                    <span key={k} style={{ flex: t.kinds[k], background: `var(--k-${k})` }} />
                  ))}
                </div>
                <div className="mt-3 flex flex-wrap items-center gap-x-3 gap-y-1">
                  <span className="text-sm font-medium tabular">{t.units} unit{t.units === 1 ? "" : "s"}</span>
                  {KINDS.filter((k) => t.kinds[k]).slice(0, 3).map((k) => <Kind key={k} kind={k} />)}
                </div>
                <div className="mt-2 font-mono text-[10.5px] text-muted-foreground">
                  updated {t.updated}{t.stale ? <span className="text-amber"> · {t.stale} to re-confirm</span> : null}
                </div>
              </Link>
            </motion.div>
          ))}
        </div>
      )}
    </>
  );
}
