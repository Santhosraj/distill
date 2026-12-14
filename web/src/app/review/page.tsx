"use client";

import { Check, ChevronLeft, ChevronRight, Pencil, Quote, X } from "lucide-react";
import { AnimatePresence, motion } from "motion/react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useState } from "react";
import { toast } from "sonner";
import { mutate } from "swr";
import { ago, Diff, Empty, Eyebrow, Kind, Loading, Op, PageHead, Prose, SourcePath } from "@/components/bits";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { type ChangeView, type Me, type Pending, send, useApi } from "@/lib/api";
import { cn } from "@/lib/utils";

const WHY_HELD: Record<string, string> = {
  SUPERSEDE: "It would replace knowledge people already rely on.",
  CONTRADICT: "Two sources disagree; a person has to say which is right.",
  ARCHIVE: "It would retire knowledge from use.",
};

function Confidence({ v }: { v: number }) {
  const pct = Math.round(v * 100);
  return (
    <div className="flex items-center gap-2">
      <div className="h-1.5 w-20 overflow-hidden rounded-full bg-muted">
        <motion.div className={cn("h-full rounded-full", pct >= 75 ? "bg-lime" : pct >= 50 ? "bg-amber" : "bg-rose")}
          initial={{ width: 0 }} animate={{ width: `${pct}%` }} transition={{ duration: 0.6 }} />
      </div>
      <span className="font-mono text-[11px] tabular text-muted-foreground">{pct}%</span>
    </div>
  );
}

function Detail({ id, reviewer, onDone, nav }: {
  id: string; reviewer: boolean; onDone: () => void; nav: { prev?: string; next?: string; go: (id: string) => void };
}) {
  const { data: c, error } = useApi<ChangeView>(`/api/pending/${id}`);
  const [editing, setEditing] = useState(false);
  const [body, setBody] = useState<string | null>(null);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState<"approve" | "reject" | null>(null);

  if (error) return <Empty>{String(error.message)}</Empty>;
  if (!c) return <div className="rounded-xl border bg-card p-8"><Loading lines={6} /></div>;

  const current = c.current[0];
  const decide = async (what: "approve" | "reject") => {
    if (what === "reject" && !note.trim()) { toast.error("Say why, so the curator learns from it."); return; }
    setBusy(what);
    try {
      const edited = editing && body != null && body.trim() !== (c.proposed?.body ?? "").trim() ? body : undefined;
      await send(`/api/changes/${c.id}/${what}`, { note: note.trim() || undefined, body: edited });
      toast.success(what === "approve" ? "Approved — it's live for every agent." : "Rejected. The curator will remember why.");
      mutate("/api/pending"); mutate("/api/inbox");
      onDone();
    } catch (e) {
      toast.error((e as Error).message);
    } finally { setBusy(null); }
  };

  return (
    <motion.article key={c.id} initial={{ opacity: 0, x: 16 }} animate={{ opacity: 1, x: 0 }} transition={{ duration: 0.3 }}
      className="overflow-hidden rounded-xl border bg-card">
      <header className="border-b bg-muted/30 p-6">
        <div className="mb-3 flex flex-wrap items-center gap-3">
          <Op op={c.op} />
          {c.proposed && <Kind kind={c.proposed.kind} />}
          <Confidence v={c.confidence} />
          <div className="ml-auto flex gap-1">
            <Button variant="ghost" size="icon-sm" disabled={!nav.prev} onClick={() => nav.prev && nav.go(nav.prev)} aria-label="Previous"><ChevronLeft /></Button>
            <Button variant="ghost" size="icon-sm" disabled={!nav.next} onClick={() => nav.next && nav.go(nav.next)} aria-label="Next"><ChevronRight /></Button>
          </div>
        </div>
        <h2 className="text-balance text-2xl font-semibold tracking-tight">{c.proposed?.title ?? current?.title ?? c.id}</h2>
        <p className="mt-2 text-sm text-muted-foreground">{c.why}</p>
        {WHY_HELD[c.op] && <p className="mt-2 text-xs font-medium text-amber">Held for you: {WHY_HELD[c.op]}</p>}
      </header>

      <div className="grid gap-px bg-border md:grid-cols-2">
        <section className="bg-card p-6">
          <Eyebrow className="mb-3">Now</Eyebrow>
          {current ? (
            <>
              <Link href={`/unit/?id=${current.id}`} className="text-sm font-medium hover:text-primary">{current.title}</Link>
              <div className="mt-2 text-sm leading-relaxed text-muted-foreground"><Prose text={current.body} /></div>
            </>
          ) : <p className="text-sm text-muted-foreground">Nothing yet. This would be new knowledge.</p>}
        </section>
        <section className="bg-card p-6">
          <div className="mb-3 flex items-center justify-between">
            <Eyebrow>{c.op === "ARCHIVE" ? "Proposed: retire it" : "Proposed"}</Eyebrow>
            {reviewer && c.proposed && (
              <Button variant="ghost" size="xs" onClick={() => setEditing((e) => !e)}><Pencil />{editing ? "Show changes" : "Edit wording"}</Button>
            )}
          </div>
          {editing ? (
            <Textarea value={body ?? c.proposed?.body ?? ""} onChange={(e) => setBody(e.target.value)} className="min-h-48 font-mono text-[13px]" />
          ) : c.proposed ? (
            <div className="text-sm">{current ? <Diff a={current.body} b={c.proposed.body} /> : <Prose text={c.proposed.body} />}</div>
          ) : <p className="text-sm text-muted-foreground">Retire the current text.</p>}
        </section>
      </div>

      {!!c.proposed?.sources.length && (
        <section className="border-t p-6">
          <Eyebrow className="mb-3">Evidence</Eyebrow>
          <div className="space-y-3">
            {c.proposed.sources.map((s, i) => (
              <figure key={i} className="relative rounded-xl border-l-2 border-primary bg-muted/40 py-3 pl-9 pr-4">
                <Quote className="absolute left-3 top-3.5 size-3.5 text-primary/70" />
                <blockquote className="text-sm italic leading-relaxed">“{s.quote}”</blockquote>
                <figcaption className="mt-2 font-mono text-[11px] text-muted-foreground">
                  {s.title}{s.author ? ` · ${s.author}` : ""} · {s.connector}
                  <SourcePath uri={s.uri} title={s.title} />
                </figcaption>
              </figure>
            ))}
          </div>
        </section>
      )}

      {reviewer ? (
        <footer className="flex flex-col gap-3 border-t bg-muted/20 p-6 md:flex-row md:items-end">
          <Textarea value={note} onChange={(e) => setNote(e.target.value)} rows={2}
            placeholder="A note for the record (needed to reject)" className="min-h-0 flex-1 resize-none bg-card" />
          <div className="flex gap-2">
            <Button variant="outline" size="lg" disabled={!!busy} onClick={() => decide("reject")}><X />{busy === "reject" ? "Rejecting…" : "Reject"}</Button>
            <Button size="lg" disabled={!!busy} onClick={() => decide("approve")}><Check />{busy === "approve" ? "Approving…" : editing ? "Approve edited" : "Approve"}</Button>
          </div>
        </footer>
      ) : (
        <footer className="border-t p-6 text-sm text-muted-foreground">Only reviewers decide changes. You can still read the evidence.</footer>
      )}
    </motion.article>
  );
}

function Review() {
  const router = useRouter();
  const params = useSearchParams();
  const { data: me } = useApi<Me>("/api/me");
  const { data: items, error } = useApi<Pending[]>("/api/pending", { refreshInterval: 30000 });
  const sel = params.get("c") ?? items?.[0]?.id ?? null;
  const at = items?.findIndex((p) => p.id === sel) ?? -1;
  const go = (id: string) => router.replace(`/review/?c=${id}`, { scroll: false });

  return (
    <>
      <PageHead eyebrow="Work" title="Review"
        lede="The curator applies safe changes itself. These are the ones that replace, contradict or retire what people rely on, so a person signs off." />
      {error ? <Empty>{String(error.message)}</Empty> : !items ? <Loading lines={5} /> : items.length === 0 ? (
        <motion.div initial={{ scale: 0.96, opacity: 0 }} animate={{ scale: 1, opacity: 1 }}
          className="grid place-items-center rounded-xl border bg-card py-20 text-center">
          <div className="mb-4 grid size-14 place-items-center rounded-full bg-lime/30"><Check className="size-6" /></div>
          <div className="text-xl font-semibold">All caught up</div>
          <p className="mt-1 text-sm text-muted-foreground">Nothing is waiting for a decision.</p>
        </motion.div>
      ) : (
        <div className="grid gap-6 lg:grid-cols-[300px_1fr]">
          <ul className="space-y-1.5 lg:sticky lg:top-6 lg:max-h-[80vh] lg:self-start lg:overflow-y-auto">
            <AnimatePresence initial={false}>
              {items.map((p) => (
                <motion.li key={p.id} layout exit={{ opacity: 0, x: -20, height: 0 }}>
                  <button onClick={() => go(p.id)}
                    className={cn("w-full rounded-xl border p-3 text-left transition",
                      p.id === sel ? "border-primary/50 bg-card shadow-md shadow-primary/5" : "border-transparent hover:bg-card/70")}>
                    <div className="flex items-center gap-2">
                      <span className="font-mono text-[11px] text-muted-foreground">#{p.n}</span>
                      <Op op={p.op} />
                      <span className="ml-auto font-mono text-[10.5px] text-muted-foreground">{ago(p.created)}</span>
                    </div>
                    <div className="mt-1.5 line-clamp-2 text-sm font-medium">{p.title || p.why}</div>
                    {p.source && <div className="mt-1 truncate font-mono text-[10.5px] text-muted-foreground">{p.source}</div>}
                  </button>
                </motion.li>
              ))}
            </AnimatePresence>
          </ul>
          {sel && (
            <Detail key={sel} id={sel} reviewer={!!me?.reviewer}
              nav={{ prev: items[at - 1]?.id, next: items[at + 1]?.id, go }}
              onDone={() => { const nxt = items[at + 1]?.id ?? items[at - 1]?.id; if (nxt) go(nxt); else router.replace("/review/"); }} />
          )}
        </div>
      )}
    </>
  );
}

export default function Page() {
  return <Suspense fallback={<Loading lines={5} />}><Review /></Suspense>;
}
