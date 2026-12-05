"use client";

import { Clock } from "lucide-react";
import { motion } from "motion/react";
import Link from "next/link";
import { Kind, who } from "@/components/bits";
import type { Summary, Unit } from "@/lib/api";

/** A full unit, shaped like a catalog summary. */
export const summarize = (u: Unit & { overdue_days?: number }): Summary & { overdue_days?: number } => ({
  id: u.id, kind: u.kind, title: u.title, topics: u.topics, owner: u.steward?.owner ?? u.owner,
  updated: u.updated_at, stale: u.steward?.stale, overdue_days: u.overdue_days,
  summary: (u.body.split(/\r?\n/).find((l) => l.trim()) ?? "").replace(/^[#>*\-\s]+/, "").slice(0, 200),
});

/** Units as an editorial list: kind, title, one-line summary, owner and date. */
export function UnitList({ units, extra }: { units: (Summary & { overdue_days?: number })[]; extra?: (u: Summary & { overdue_days?: number }) => React.ReactNode }) {
  return (
    <ul className="divide-y overflow-hidden rounded-2xl border bg-card">
      {units.map((u, i) => (
        <motion.li key={u.id} initial={{ opacity: 0 }} animate={{ opacity: 1 }} transition={{ delay: Math.min(i, 20) * 0.015 }}>
          <Link href={`/unit/?id=${u.id}`} className="group grid gap-1 px-5 py-4 transition hover:bg-muted/40 md:grid-cols-[110px_1fr_auto] md:gap-5">
            <div className="pt-0.5"><Kind kind={u.kind} /></div>
            <div className="min-w-0">
              <div className="font-medium group-hover:text-primary">{u.title}</div>
              <p className="mt-1 line-clamp-2 text-sm text-muted-foreground">{u.summary}</p>
              {u.topics.length > 0 && (
                <div className="mt-2 flex flex-wrap gap-1">
                  {u.topics.slice(0, 4).map((t) => <span key={t} className="rounded-md bg-muted px-1.5 py-0.5 text-[11px] text-muted-foreground">{t}</span>)}
                </div>
              )}
            </div>
            <div className="flex items-start gap-3 font-mono text-[10.5px] text-muted-foreground md:flex-col md:items-end md:gap-1">
              <span>{u.updated?.slice(0, 10)}</span>
              {u.owner && <span>{who(u.owner)}</span>}
              {u.stale && <span className="inline-flex items-center gap-1 text-amber"><Clock className="size-3" />re-confirm</span>}
              {extra?.(u)}
            </div>
          </Link>
        </motion.li>
      ))}
    </ul>
  );
}
