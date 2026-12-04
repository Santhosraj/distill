"use client";

import { ArrowRight, Workflow } from "lucide-react";
import { motion } from "motion/react";
import Link from "next/link";
import { ago, Empty, Loading, Op, PageHead, Pill, who } from "@/components/bits";
import { type Session, useApi } from "@/lib/api";

const waiting = (s: Session) => s.status.startsWith("waiting");

export default function Sessions() {
  const { data, error } = useApi<Session[]>("/api/sessions", { refreshInterval: 30000 });
  return (
    <>
      <PageHead eyebrow="Agents" title="Agent sessions"
        lede="Transcripts that agent platforms handed over at the end of a session. They are never served as-is: the curator reads them on its next sleep, and anything worth keeping waits for a reviewer." />
      {error ? <Empty>{String(error.message)}</Empty> : !data ? <Loading lines={6} /> : data.length === 0 ? (
        <Empty>No sessions yet. Connect Claude Code with session sharing on, and finished sessions show up here.</Empty>
      ) : (
        <div className="space-y-3">
          {data.map((s, i) => (
            <motion.article key={s.id} initial={{ opacity: 0, y: 10 }} animate={{ opacity: 1, y: 0 }} transition={{ delay: Math.min(i, 12) * 0.03 }}
              className="rounded-2xl border bg-card p-5">
              <div className="flex flex-wrap items-center gap-2">
                <span className="grid size-8 place-items-center rounded-lg bg-primary/10 text-primary"><Workflow className="size-4" /></span>
                <div className="min-w-0 flex-1">
                  <div className="truncate font-medium">{s.title || s.session || s.id}</div>
                  <div className="font-mono text-[10.5px] text-muted-foreground">{who(s.agent) || "agent"} · {ago(s.received)}</div>
                </div>
                <Pill tone={s.status === "read" ? "lime" : waiting(s) ? "live" : "default"} live={waiting(s)}>{waiting(s) ? "waiting" : s.status}</Pill>
              </div>
              {s.learned.length > 0 ? (
                <ul className="mt-4 space-y-1.5 border-t pt-4">
                  {s.learned.map((l) => (
                    <li key={l.change}>
                      <Link href={l.status === "pending" ? `/review/?c=${l.change}` : `/unit/?id=${l.unit}`}
                        className="group flex items-center gap-3 rounded-lg px-2 py-1.5 text-sm hover:bg-muted/50">
                        <Op op={l.op} />
                        <span className="flex-1 truncate">{l.title}</span>
                        <span className="font-mono text-[10.5px] text-muted-foreground">{l.status}</span>
                        <ArrowRight className="size-3.5 text-muted-foreground transition group-hover:translate-x-0.5" />
                      </Link>
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="mt-3 text-sm text-muted-foreground">{waiting(s) ? "Waiting for the next sleep." : "Nothing new came out of this one."}</p>
              )}
            </motion.article>
          ))}
        </div>
      )}
    </>
  );
}
