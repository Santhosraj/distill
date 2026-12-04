"use client";

import { Flag, HelpCircle, X } from "lucide-react";
import { AnimatePresence, motion } from "motion/react";
import Link from "next/link";
import { toast } from "sonner";
import { mutate } from "swr";
import { ago, Empty, Eyebrow, Loading, PageHead, who } from "@/components/bits";
import { Button } from "@/components/ui/button";
import { type Inbox, type Me, send, type Signal, useApi } from "@/lib/api";

function Signals({ title, hint, items, icon: Icon, tone, reviewer }: {
  title: string; hint: string; items: Signal[]; icon: typeof Flag; tone: string; reviewer: boolean;
}) {
  const dismiss = async (id: string) => {
    try { await send(`/api/signals/${id}/dismiss`); mutate("/api/inbox"); toast.success("Dismissed."); }
    catch (e) { toast.error((e as Error).message); }
  };
  return (
    <section>
      <div className="mb-4 flex items-end justify-between">
        <div>
          <Eyebrow>{title}</Eyebrow>
          <p className="mt-1 text-sm text-muted-foreground">{hint}</p>
        </div>
        <span className="font-mono text-sm tabular text-muted-foreground">{items.length}</span>
      </div>
      {items.length === 0 ? <Empty>Nothing here.</Empty> : (
        <ul className="space-y-2">
          <AnimatePresence initial={false}>
            {items.map((s) => (
              <motion.li key={s.id} layout initial={{ opacity: 0, y: 6 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0, x: 30 }}
                className="group flex gap-3 rounded-2xl border bg-card p-4">
                <span className="mt-0.5 grid size-7 shrink-0 place-items-center rounded-lg" style={{ background: `color-mix(in oklch, ${tone} 15%, transparent)`, color: tone }}>
                  <Icon className="size-3.5" />
                </span>
                <div className="min-w-0 flex-1">
                  <p className="text-sm">{s.text}</p>
                  {s.suggested_update && <p className="mt-1.5 rounded-lg bg-muted/60 px-3 py-2 text-sm"><span className="text-muted-foreground">Suggests: </span>{s.suggested_update}</p>}
                  <div className="mt-2 flex flex-wrap gap-x-3 font-mono text-[10.5px] text-muted-foreground">
                    <span>{who(s.reporter)}</span><span>{ago(s.created_at)}</span>
                    {s.unit_id && <Link href={`/unit/?id=${s.unit_id}`} className="text-primary hover:underline">about a unit →</Link>}
                  </div>
                </div>
                {reviewer && (
                  <Button variant="ghost" size="icon-sm" className="opacity-0 transition group-hover:opacity-100" aria-label="Dismiss" onClick={() => dismiss(s.id)}><X /></Button>
                )}
              </motion.li>
            ))}
          </AnimatePresence>
        </ul>
      )}
    </section>
  );
}

export default function InboxPage() {
  const { data: me } = useApi<Me>("/api/me");
  const { data, error } = useApi<Inbox>("/api/inbox", { refreshInterval: 20000 });
  return (
    <>
      <PageHead eyebrow="Oversee" title="Reports & gaps"
        lede="What agents and people reported as wrong, and what they asked that the knowledge couldn't answer. The curator works these into its next sleep; dismiss what isn't worth it." />
      {error ? <Empty>{String(error.message)}</Empty> : !data ? <Loading lines={6} /> : (
        <div className="grid gap-10 lg:grid-cols-2">
          <Signals title="Reported wrong" hint="Agents and people flagged these." items={data.reports} icon={Flag} tone="var(--rose)" reviewer={!!me?.reviewer} />
          <Signals title="Unanswered questions" hint="Asked, but nothing in the knowledge covered it." items={data.gaps} icon={HelpCircle} tone="var(--amber)" reviewer={!!me?.reviewer} />
        </div>
      )}
    </>
  );
}
