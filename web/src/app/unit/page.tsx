"use client";

import {
  Archive, BadgeCheck, BookOpen, Bot, Check, CircleDashed, Eye, Flag, GitCommitHorizontal, Pencil, Quote, Scale, ShieldCheck,
} from "lucide-react";
import { AnimatePresence, motion } from "motion/react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Suspense, useState } from "react";
import { toast } from "sonner";
import { mutate } from "swr";
import { ago, Empty, Eyebrow, Kind, Loading, Pill, Prose, Reveal, SourcePath, who } from "@/components/bits";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { type Me, send, type Trace, type TraceEvent, type UnitPage, useApi } from "@/lib/api";
import { cn } from "@/lib/utils";

const STAGE: Record<string, { icon: typeof Eye; color: string; label: string }> = {
  read: { icon: BookOpen, color: "var(--teal)", label: "Read" },
  proposed: { icon: CircleDashed, color: "var(--primary)", label: "Proposed" },
  decided: { icon: Scale, color: "var(--amber)", label: "Decided" },
  applied: { icon: Check, color: "var(--lime)", label: "Applied" },
  version: { icon: GitCommitHorizontal, color: "var(--muted-foreground)", label: "Version" },
  verified: { icon: BadgeCheck, color: "var(--lime)", label: "Verified" },
  used: { icon: Bot, color: "var(--k-glossary)", label: "Used" },
};

function Timeline({ events }: { events: TraceEvent[] }) {
  if (!events.length) return <Empty>No trace recorded yet.</Empty>;
  return (
    <ol className="relative ml-3 border-l border-dashed pl-7">
      {events.map((e, i) => {
        const s = STAGE[e.stage] ?? STAGE.version;
        return (
          <motion.li key={i} className="relative pb-6 last:pb-0" initial={{ opacity: 0, x: -10 }} whileInView={{ opacity: 1, x: 0 }}
            viewport={{ once: true, margin: "-20px" }} transition={{ duration: 0.35, delay: Math.min(i, 12) * 0.04 }}>
            <span className="absolute -left-[42px] grid size-7 place-items-center rounded-full border-2 bg-card" style={{ borderColor: s.color }}>
              <s.icon className="size-3.5" style={{ color: s.color }} />
            </span>
            <div className="flex flex-wrap items-baseline gap-x-2">
              <span className="font-mono text-[10.5px] font-semibold uppercase tracking-wider" style={{ color: s.color }}>{s.label}</span>
              <span className="font-mono text-[10.5px] text-muted-foreground">{e.at ? new Date(e.at).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" }) : ""}</span>
              {e.held && <span className="rounded bg-amber/15 px-1 font-mono text-[10px] text-amber">held for review</span>}
            </div>
            <div className="mt-0.5 text-sm font-medium">{e.title}</div>
            {e.detail && <p className="mt-1 line-clamp-3 text-sm text-muted-foreground">{e.detail}</p>}
            {(e.by || e.confidence != null) && (
              <div className="mt-1 font-mono text-[10.5px] text-muted-foreground">
                {e.by ? `by ${who(e.by)}` : ""}{e.by && e.confidence != null ? " · " : ""}{e.confidence != null ? `confidence ${Math.round(e.confidence * 100)}%` : ""}
              </div>
            )}
          </motion.li>
        );
      })}
    </ol>
  );
}

type Action = "edit" | "flag" | "verify" | "retire" | null;

function Actions({ u, me }: { u: UnitPage; me?: Me }) {
  const [open, setOpen] = useState<Action>(null);
  const [body, setBody] = useState(u.body);
  const [title, setTitle] = useState(u.title);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const canVerify = !!me && (me.reviewer || [me.name, ...me.groups].includes(u.steward?.owner ?? ""));

  const run = async () => {
    setBusy(true);
    try {
      if (open === "edit") {
        await send(`/api/units/${u.id}`, { title: title !== u.title ? title : undefined, body: body !== u.body ? body : undefined, note: note || undefined }, "PATCH");
        toast.success("Sent for review. It goes live once a reviewer approves.");
      } else if (open === "flag") {
        if (!note.trim()) { toast.error("Say what is wrong."); setBusy(false); return; }
        await send("/api/flags", { what_is_wrong: note, unit_id: u.id });
        toast.success("Reported. The curator looks at it on the next sleep.");
      } else if (open === "verify") {
        await send(`/api/units/${u.id}/verify`, { note: note || undefined });
        toast.success("Confirmed as still true.");
      } else if (open === "retire") {
        await send(`/api/units/${u.id}/retire`, { note: note || undefined });
        toast.success("Retirement proposed.");
      }
      setOpen(null); setNote("");
      mutate(`/api/units/${u.id}`); mutate(`/api/units/${u.id}/trace`); mutate("/api/inbox");
    } catch (e) { toast.error((e as Error).message); } finally { setBusy(false); }
  };

  const btn = (a: Exclude<Action, null>, label: string, Icon: typeof Eye, show = true) => show && (
    <Button variant={open === a ? "default" : "outline"} size="sm" onClick={() => setOpen(open === a ? null : a)}><Icon />{label}</Button>
  );

  return (
    <div>
      <div className="flex flex-wrap gap-2">
        {btn("flag", "Something's wrong", Flag)}
        {btn("edit", "Suggest an edit", Pencil)}
        {btn("verify", "Still true", ShieldCheck, canVerify)}
        {btn("retire", "Retire", Archive, !!me?.reviewer)}
      </div>
      <AnimatePresence>
        {open && (
          <motion.div initial={{ height: 0, opacity: 0 }} animate={{ height: "auto", opacity: 1 }} exit={{ height: 0, opacity: 0 }} className="overflow-hidden">
            <div className="mt-4 space-y-3 rounded-lg border bg-muted/30 p-4">
              {open === "edit" && (
                <>
                  <Input value={title} onChange={(e) => setTitle(e.target.value)} className="bg-card" />
                  <Textarea value={body} onChange={(e) => setBody(e.target.value)} className="min-h-40 bg-card font-mono text-[13px]" />
                </>
              )}
              <Textarea value={note} onChange={(e) => setNote(e.target.value)} rows={2} className="min-h-0 bg-card"
                placeholder={open === "flag" ? "What is wrong or missing? Where did you see the right answer?" : "A note for the record (optional)"} />
              <div className="flex justify-end gap-2">
                <Button variant="ghost" size="sm" onClick={() => setOpen(null)}>Cancel</Button>
                <Button size="sm" disabled={busy} onClick={run}>{busy ? "Sending…" : { edit: "Send for review", flag: "Report", verify: "Confirm", retire: "Propose retirement" }[open]}</Button>
              </div>
            </div>
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}

function UnitView() {
  const id = useSearchParams().get("id") ?? "";
  const { data: me } = useApi<Me>("/api/me");
  const { data: u, error } = useApi<UnitPage>(id ? `/api/units/${id}` : null);
  const { data: trace } = useApi<Trace>(id ? `/api/units/${id}/trace` : null);

  if (!id) return <Empty>No unit selected.</Empty>;
  if (error) return <Empty>{String(error.message)}</Empty>;
  if (!u) return <Loading lines={8} />;

  const st = u.steward;
  return (
    <div className="grid gap-10 lg:grid-cols-[1fr_300px]">
      <div className="min-w-0">
        <Reveal>
          <div className="mb-4 flex flex-wrap items-center gap-2">
            <Kind kind={u.kind} />
            <Pill tone={u.status === "active" ? "lime" : "warn"}>{u.status}</Pill>
            <Pill>v{u.version}</Pill>
            {st?.stale && <Pill tone="warn">needs re-confirming</Pill>}
          </div>
          <h1 className="text-balance text-3xl font-semibold tracking-tight md:text-4xl">{u.title}</h1>
          {u.superseded_by && (
            <Link href={`/unit/?id=${u.superseded_by}`} className="mt-3 inline-block text-sm text-primary hover:underline">Replaced by a newer version →</Link>
          )}
        </Reveal>
        <Reveal i={1} className="mt-6 text-[15.5px] leading-[1.75]"><Prose text={u.body} /></Reveal>
        {u.topics.length > 0 && (
          <div className="mt-5 flex flex-wrap gap-1.5">
            {u.topics.map((t) => <Link key={t} href={`/topic/?t=${encodeURIComponent(t)}`} className="rounded-full border bg-card px-3 py-1 text-xs hover:border-primary/40 hover:text-primary">{t}</Link>)}
          </div>
        )}
        <div className="mt-8"><Actions key={u.version} u={u} me={me} /></div>

        <section className="mt-12">
          <Eyebrow className="mb-4">Evidence · {u.sources.length} source{u.sources.length === 1 ? "" : "s"}</Eyebrow>
          <div className="space-y-3">
            {u.sources.map((s, i) => (
              <figure key={i} className="relative rounded-xl border-l-2 border-teal bg-card py-3 pl-9 pr-4">
                <Quote className="absolute left-3 top-3.5 size-3.5 text-teal" />
                {s.quote && <blockquote className="text-sm italic leading-relaxed">“{s.quote}”</blockquote>}
                <figcaption className="mt-2 break-all font-mono text-[11px] text-muted-foreground">
                  {s.title || s.uri}{s.author ? ` · ${s.author}` : ""} · {s.connector}{s.timestamp ? ` · ${s.timestamp.slice(0, 10)}` : ""}
                  <SourcePath uri={s.uri} title={s.title} />
                </figcaption>
              </figure>
            ))}
          </div>
        </section>

        <section className="mt-12">
          <Eyebrow className="mb-2">Trace</Eyebrow>
          <h2 className="mb-6 text-xl font-semibold tracking-tight">How this came to be, and who uses it</h2>
          {trace ? <Timeline events={trace.events} /> : <Loading />}
        </section>

        {u.history.length > 0 && (
          <section className="mt-12">
            <Eyebrow className="mb-4">Earlier versions</Eyebrow>
            <ul className="space-y-2">
              {u.history.map((h) => (
                <li key={h.id}>
                  <Link href={`/unit/?id=${h.id}`} className="flex items-center gap-3 rounded-xl border bg-card px-4 py-3 text-sm hover:border-foreground/20">
                    <span className="font-mono text-[11px] text-muted-foreground">v{h.version}</span>
                    <span className="flex-1 truncate">{h.title}</span>
                    <span className="font-mono text-[11px] text-muted-foreground">{h.status}</span>
                  </Link>
                </li>
              ))}
            </ul>
          </section>
        )}
      </div>

      <aside className="space-y-4 lg:sticky lg:top-8 lg:self-start">
        <div className="rounded-lg border bg-card p-5">
          <Eyebrow className="mb-4">Stewardship</Eyebrow>
          <dl className="space-y-3 text-sm">
            {[
              ["Owner", who(st?.owner) || "nobody yet"],
              ["Fresh since", st?.fresh_since ? ago(st.fresh_since) : "—"],
              ["Re-confirm by", st?.due ? st.due.slice(0, 10) : "no deadline"],
              ["Verified by", u.verified_by ? `${who(u.verified_by)} · ${ago(u.last_verified)}` : "not yet"],
              ["Written by", who(u.generated_by) || "—"],
              ["Confidence", `${Math.round(u.confidence * 100)}%`],
              ["Readable by", u.acl.join(", ")],
            ].map(([k, v]) => (
              <div key={k} className="flex justify-between gap-4">
                <dt className="text-muted-foreground">{k}</dt>
                <dd className={cn("text-right font-medium", k === "Re-confirm by" && st?.stale && "text-amber")}>{v}</dd>
              </div>
            ))}
          </dl>
        </div>
        {!!trace?.usage.length && (
          <div className="rounded-lg border bg-card p-5">
            <Eyebrow className="mb-4">Used by</Eyebrow>
            <ul className="space-y-2.5">
              {trace.usage.map((x, i) => (
                <li key={i} className="flex items-center gap-2 text-sm">
                  <Bot className="size-3.5 text-muted-foreground" />
                  <span className="flex-1 truncate">{who(x.by)}</span>
                  <span className="font-mono text-[10.5px] text-muted-foreground">{x.how} ×{x.n}</span>
                </li>
              ))}
            </ul>
          </div>
        )}
        {u.commits.length > 0 && (
          <div className="rounded-lg border bg-card p-5">
            <Eyebrow className="mb-4">Git history</Eyebrow>
            <ul className="space-y-2">
              {u.commits.slice(0, 8).map((c) => (
                <li key={c.commit} className="text-xs">
                  <span className="font-mono text-primary">{c.commit.slice(0, 7)}</span>{" "}
                  <span className="text-muted-foreground">{c.message}</span>
                </li>
              ))}
            </ul>
          </div>
        )}
        <div className="px-1 font-mono text-[10px] text-muted-foreground break-all">{u.id}</div>
      </aside>
    </div>
  );
}

export default function Page() {
  return <Suspense fallback={<Loading />}><UnitView /></Suspense>;
}
