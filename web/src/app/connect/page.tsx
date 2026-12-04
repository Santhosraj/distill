"use client";

import { Check, Copy, Terminal } from "lucide-react";
import { AnimatePresence, motion } from "motion/react";
import { useState } from "react";
import { toast } from "sonner";
import { Empty, Eyebrow, Loading, PageHead, Pill, Reveal } from "@/components/bits";
import { Button } from "@/components/ui/button";
import { useApi } from "@/lib/api";
import { cn } from "@/lib/utils";

type Guide = { platform: string; title: string; kind: string; summary: string; steps: string[]; file: string | null; snippet: string; lang: string; installable: boolean };
type Connect = { url: string; placeholder: string; sign_in: boolean; guides: Guide[] };

function Copyable({ text, className }: { text: string; className?: string }) {
  const [done, setDone] = useState(false);
  return (
    <Button variant="ghost" size="icon-xs" className={className} aria-label="Copy"
      onClick={() => { navigator.clipboard.writeText(text); setDone(true); toast.success("Copied."); setTimeout(() => setDone(false), 1500); }}>
      {done ? <Check /> : <Copy />}
    </Button>
  );
}

const CLI: Record<string, string> = { "claude-code": "claude-code", codex: "codex", "claude-desktop": "claude-desktop --install" };

export default function ConnectPage() {
  const { data, error } = useApi<Connect>("/api/connect");
  const [sel, setSel] = useState<string | null>(null);
  const g = data?.guides.find((x) => x.platform === sel) ?? data?.guides[0];

  return (
    <>
      <PageHead eyebrow="Agents" title={<>Connect an <span className="text-gradient">agent</span></>}
        lede="Give Claude Code, claude.ai, Codex or any MCP client the organization's knowledge. With sign-in on, people just sign in with their account — no keys to handle.">
        {data && (
          <div className="mt-5 flex flex-wrap items-center gap-2">
            <Pill tone={data.sign_in ? "lime" : "warn"}>{data.sign_in ? "sign-in on" : "keys only"}</Pill>
            <code className="rounded-full border bg-card px-3 py-0.5 font-mono text-xs">{data.url}</code>
          </div>
        )}
      </PageHead>

      <Reveal className="mb-10 overflow-hidden rounded-3xl border bg-foreground p-6 text-background md:p-8">
        <div className="mb-3 flex items-center gap-2 font-mono text-[11px] uppercase tracking-[0.14em] opacity-70"><Terminal className="size-3.5" />Fastest: from the terminal</div>
        <div className="space-y-2 font-mono text-sm">
          {[`distill-agent login ${data?.url ?? ""}`, `distill-agent connect ${g ? CLI[g.platform] ?? "claude-code" : "claude-code"}`].map((l) => (
            <div key={l} className="flex items-center gap-3 rounded-xl bg-background/10 px-4 py-2.5">
              <span className="text-lime">$</span><span className="flex-1 truncate">{l}</span>
              <Copyable text={l} className="text-background hover:bg-background/10 hover:text-background" />
            </div>
          ))}
        </div>
      </Reveal>

      {error ? <Empty>{String(error.message)}</Empty> : !data ? <Loading lines={6} /> : (
        <div className="grid gap-6 lg:grid-cols-[240px_1fr]">
          <div className="flex gap-1.5 overflow-x-auto pb-1 lg:flex-col lg:overflow-visible">
            {data.guides.map((x) => (
              <button key={x.platform} onClick={() => setSel(x.platform)}
                className={cn("relative shrink-0 rounded-xl px-4 py-2.5 text-left text-sm transition", g?.platform === x.platform ? "text-foreground" : "text-muted-foreground hover:bg-card/70")}>
                {g?.platform === x.platform && <motion.span layoutId="guide" className="absolute inset-0 rounded-xl border bg-card shadow-sm" transition={{ type: "spring", stiffness: 500, damping: 40 }} />}
                <span className="relative block font-medium">{x.title}</span>
                <span className="relative block font-mono text-[10.5px] text-muted-foreground">{x.kind}</span>
              </button>
            ))}
          </div>
          <AnimatePresence mode="wait">
            {g && (
              <motion.div key={g.platform} initial={{ opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0, y: -6 }} transition={{ duration: 0.2 }}
                className="min-w-0 rounded-3xl border bg-card p-6 md:p-8">
                <h2 className="text-2xl font-semibold tracking-tight">{g.title}</h2>
                <p className="mt-2 text-sm text-muted-foreground">{g.summary}</p>
                {g.steps.length > 0 && (
                  <ol className="mt-6 space-y-3">
                    {g.steps.map((s, i) => (
                      <li key={i} className="flex gap-3 text-sm">
                        <span className="grid size-6 shrink-0 place-items-center rounded-full bg-primary/10 font-mono text-[11px] font-semibold text-primary">{i + 1}</span>
                        <span className="pt-0.5 leading-relaxed">{s}</span>
                      </li>
                    ))}
                  </ol>
                )}
                {g.snippet && (
                  <div className="mt-6">
                    <div className="mb-2 flex items-center justify-between">
                      <Eyebrow>{g.file ?? g.lang}</Eyebrow>
                      <Copyable text={g.snippet} />
                    </div>
                    <pre className="overflow-x-auto rounded-2xl border bg-muted/40 p-4 font-mono text-[12.5px] leading-relaxed">
                      {g.snippet.split(data.placeholder).flatMap((part, i) => i === 0 ? [part] : [
                        <mark key={i} className="rounded bg-amber/25 px-1 text-foreground">{data.placeholder}</mark>, part])}
                    </pre>
                    {g.snippet.includes(data.placeholder) && (
                      <p className="mt-2 text-xs text-muted-foreground">Replace the highlighted key with one from the Agents page.</p>
                    )}
                  </div>
                )}
              </motion.div>
            )}
          </AnimatePresence>
        </div>
      )}
    </>
  );
}
