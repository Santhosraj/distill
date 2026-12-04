"use client";

import { ArrowUp, Bot, Check, Sparkles, User, Wrench, X } from "lucide-react";
import { AnimatePresence, motion } from "motion/react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { type FormEvent, Suspense, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { mutate } from "swr";
import { Loading, PageHead, Prose } from "@/components/bits";
import { Button } from "@/components/ui/button";
import { type Me, send, useApi } from "@/lib/api";
import { cn } from "@/lib/utils";

type Citation = { n: number; kind: "brief" | "unit" | "raw"; id: string; title: string; uri: string | null };
type AskOut = { answer: string; answered: boolean; citations: Citation[]; used_brief: boolean; latency_ms: number };
type Proposal = { tool: string; args: Record<string, unknown>; summary: string };
type TurnOut = { reply: string; proposal: Proposal | null; steps: { tool: string; args: unknown; ok: boolean }[] };
type Msg =
  | { role: "user"; content: string }
  | { role: "answer"; content: string; out: AskOut }
  | { role: "assistant"; content: string; turn: TurnOut; done?: "yes" | "no" }
  | { role: "pending" }
  | { role: "error"; content: string };

const SUGGEST = {
  ask: ["What changed this week?", "Who owns the data pipeline?", "How do we deploy a new model?"],
  operate: ["What needs me today?", "Show the waiting changes", "Run a sleep now"],
};

function Cites({ cs }: { cs: Citation[] }) {
  if (!cs.length) return null;
  return (
    <div className="mt-3 flex flex-wrap gap-1.5">
      {cs.map((c) => {
        const inner = (<><span className="font-mono text-[10px] text-primary">[{c.n}]</span><span className="truncate">{c.title}</span></>);
        const cls = "inline-flex max-w-72 items-center gap-1.5 rounded-full border bg-background px-2.5 py-1 text-xs transition hover:border-primary/50";
        return c.kind === "raw"
          ? <span key={c.n} className={cls} title={c.uri ?? ""}>{inner}</span>
          : <Link key={c.n} href={c.kind === "brief" ? `/topic/?t=${encodeURIComponent(c.title.replace(/^Brief:\s*/i, ""))}` : `/unit/?id=${c.id}`} className={cls}>{inner}</Link>;
      })}
    </div>
  );
}

function Bubble({ m, onDecide }: { m: Msg; onDecide: (yes: boolean) => void }) {
  if (m.role === "pending") {
    return (
      <div className="flex items-center gap-3 text-sm text-muted-foreground">
        <span className="grid size-8 place-items-center rounded-full bg-primary/10"><Sparkles className="size-4 animate-pulse text-primary" /></span>
        <span className="flex gap-1">{[0, 1, 2].map((i) => (
          <motion.span key={i} className="size-1.5 rounded-full bg-muted-foreground" animate={{ opacity: [0.2, 1, 0.2] }} transition={{ repeat: Infinity, duration: 1.2, delay: i * 0.2 }} />
        ))}</span>
      </div>
    );
  }
  if (m.role === "error") {
    return (
      <div className="flex gap-3">
        <span className="grid size-8 shrink-0 place-items-center rounded-full bg-rose/15 text-rose"><X className="size-4" /></span>
        <div className="rounded-2xl rounded-tl-md border border-rose/30 bg-rose/5 px-4 py-3 text-sm leading-relaxed">
          <div className="font-medium">That didn&apos;t work</div>
          <div className="mt-1 text-muted-foreground"><Prose text={m.content} /></div>
        </div>
      </div>
    );
  }
  if (m.role === "user") {
    return (
      <div className="flex justify-end gap-3">
        <div className="max-w-[80%] rounded-2xl rounded-br-md bg-foreground px-4 py-2.5 text-sm text-background">{m.content}</div>
        <span className="grid size-8 shrink-0 place-items-center rounded-full bg-muted"><User className="size-4" /></span>
      </div>
    );
  }
  return (
    <div className="flex gap-3">
      <span className="grid size-8 shrink-0 place-items-center rounded-full bg-gradient-to-br from-primary to-teal text-white">
        {m.role === "answer" ? <Sparkles className="size-4" /> : <Bot className="size-4" />}
      </span>
      <div className="min-w-0 flex-1">
        <div className={cn("rounded-2xl rounded-tl-md border bg-card px-4 py-3 text-sm leading-relaxed",
          m.role === "answer" && !m.out.answered && "border-amber/40")}>
          <Prose text={m.content} />
          {m.role === "answer" && <Cites cs={m.out.citations} />}
          {m.role === "assistant" && m.turn.steps.length > 0 && (
            <div className="mt-3 flex flex-wrap gap-1">
              {m.turn.steps.map((s, i) => (
                <span key={i} className={cn("inline-flex items-center gap-1 rounded-md bg-muted px-1.5 py-0.5 font-mono text-[10.5px]", !s.ok && "text-rose")}>
                  <Wrench className="size-3" />{s.tool}
                </span>
              ))}
            </div>
          )}
          {m.role === "assistant" && m.turn.proposal && (
            <div className="mt-3 rounded-xl border border-primary/30 bg-primary/5 p-3">
              <div className="text-xs font-medium">{m.turn.proposal.summary}</div>
              {m.done ? (
                <div className="mt-2 font-mono text-[11px] text-muted-foreground">{m.done === "yes" ? "done" : "not done"}</div>
              ) : (
                <div className="mt-2 flex gap-2">
                  <Button size="xs" onClick={() => onDecide(true)}><Check />Do it</Button>
                  <Button size="xs" variant="outline" onClick={() => onDecide(false)}><X />No</Button>
                </div>
              )}
            </div>
          )}
        </div>
        {m.role === "answer" && (
          <div className="mt-1.5 font-mono text-[10.5px] text-muted-foreground">
            {m.out.answered ? "answered" : "not answered — recorded as a gap for the curator"} · {m.out.used_brief ? "from a brief · " : ""}{(m.out.latency_ms / 1000).toFixed(1)}s
          </div>
        )}
      </div>
    </div>
  );
}

function Ask() {
  const params = useSearchParams();
  const { data: me } = useApi<Me>("/api/me");
  const [mode, setMode] = useState<"ask" | "operate">("ask");
  const [msgs, setMsgs] = useState<Msg[]>([]);
  const [text, setText] = useState("");
  const busy = msgs.at(-1)?.role === "pending";
  const end = useRef<HTMLDivElement>(null);
  const asked = useRef(false);

  useEffect(() => { end.current?.scrollIntoView({ behavior: "smooth", block: "end" }); }, [msgs]);

  const submit = async (q: string) => {
    q = q.trim();
    if (!q || busy) return;
    setText("");
    const history = [...msgs, { role: "user", content: q } as Msg];
    setMsgs([...history, { role: "pending" }]);
    try {
      if (mode === "ask") {
        const out = await send<AskOut>("/api/ask", { question: q });
        setMsgs([...history, { role: "answer", content: out.answer, out }]);
      } else {
        const convo = history.filter((m): m is Extract<Msg, { role: "user" | "answer" | "assistant" }> => m.role !== "pending" && m.role !== "error")
          .map((m) => ({ role: m.role === "user" ? "user" : "assistant", content: m.content }));
        const turn = await send<TurnOut>("/api/assistant", { messages: convo });
        setMsgs([...history, { role: "assistant", content: turn.reply, turn }]);
      }
    } catch (e) {
      setMsgs([...history, { role: "error", content: (e as Error).message }]);
    }
  };

  useEffect(() => {
    const q = params.get("q");
    if (q && !asked.current) { asked.current = true; submit(q); }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [params]);

  const decide = async (i: number, yes: boolean) => {
    const m = msgs[i];
    if (m.role !== "assistant" || !m.turn.proposal) return;
    const mark = (done: "yes" | "no") => setMsgs((all) => all.map((x, k) => (k === i ? { ...x, done } as Msg : x)));
    if (!yes) { mark("no"); return; }
    try {
      await send("/api/assistant/execute", { tool: m.turn.proposal.tool, args: m.turn.proposal.args });
      mark("yes"); toast.success("Done."); mutate("/api/inbox"); mutate("/api/pending");
    } catch (e) { toast.error((e as Error).message); }
  };

  const onSubmit = (e: FormEvent) => { e.preventDefault(); submit(text); };

  return (
    <div className="mx-auto max-w-3xl">
      <PageHead eyebrow={mode === "ask" ? "Ask" : "Operate"}
        title={mode === "ask" ? <>Ask what <span className="text-gradient">{me?.org ?? "we"}</span> knows</> : <>Run the factory by <span className="text-gradient">talking</span></>}
        lede={mode === "ask" ? "Answers come only from curated knowledge, with every claim cited. If nothing covers it, it says so — and the gap goes to the curator."
          : "The operator agent looks things up on its own. Anything that changes the factory comes back as a proposal for you to confirm."} />

      <div className="mb-6 inline-flex rounded-full border bg-card p-1">
        {(["ask", "operate"] as const).map((k) => (
          <button key={k} onClick={() => { setMode(k); setMsgs([]); }}
            className={cn("relative rounded-full px-4 py-1.5 text-sm transition", mode === k ? "text-background" : "text-muted-foreground hover:text-foreground")}>
            {mode === k && <motion.span layoutId="mode" className="absolute inset-0 rounded-full bg-foreground" transition={{ type: "spring", stiffness: 500, damping: 40 }} />}
            <span className="relative">{k === "ask" ? "Ask knowledge" : "Operator agent"}</span>
          </button>
        ))}
      </div>

      <div className="space-y-5">
        <AnimatePresence initial={false}>
          {msgs.map((m, i) => (
            <motion.div key={i} initial={{ opacity: 0, y: 10 }} animate={{ opacity: 1, y: 0 }} transition={{ duration: 0.25 }}>
              <Bubble m={m} onDecide={(yes) => decide(i, yes)} />
            </motion.div>
          ))}
        </AnimatePresence>
        <div ref={end} />
      </div>

      {msgs.length === 0 && (
        <div className="mb-6 flex flex-wrap gap-2">
          {SUGGEST[mode].map((s) => (
            <button key={s} onClick={() => submit(s)} className="rounded-full border bg-card px-3.5 py-1.5 text-sm text-muted-foreground transition hover:border-primary/40 hover:text-foreground">{s}</button>
          ))}
        </div>
      )}

      <form onSubmit={onSubmit} className="sticky bottom-6 mt-6">
        <div className="flex items-end gap-2 rounded-2xl border bg-card/90 p-2 shadow-xl shadow-primary/5 backdrop-blur-xl focus-within:border-primary/50">
          <textarea value={text} onChange={(e) => setText(e.target.value)} rows={1}
            onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); submit(text); } }}
            placeholder={mode === "ask" ? "Ask a question…" : "Tell the factory what to do…"}
            className="max-h-40 min-h-10 flex-1 resize-none bg-transparent px-2 py-2 text-sm outline-none placeholder:text-muted-foreground" />
          <Button type="submit" size="icon-lg" className="rounded-xl" disabled={busy || !text.trim()} aria-label="Send"><ArrowUp /></Button>
        </div>
      </form>
    </div>
  );
}

export default function Page() {
  return <Suspense fallback={<Loading />}><Ask /></Suspense>;
}
