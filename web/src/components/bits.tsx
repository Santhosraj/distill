"use client";

import { animate, motion, useInView, useReducedMotion } from "motion/react";
import { type ReactNode, useEffect, useRef, useState } from "react";
import { cn } from "@/lib/utils";

/* ---------- motion ---------- */

export const ease = [0.2, 0.7, 0.2, 1] as const;

/** A quick fade-in when it mounts, staggered a little. A tool, not a scroll story. */
export function Reveal({ children, i = 0, className }: { children: ReactNode; i?: number; className?: string }) {
  const calm = useReducedMotion();
  return (
    <motion.div
      className={className}
      initial={calm ? false : { opacity: 0, y: 3 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.2, ease, delay: Math.min(i, 8) * 0.02 }}
    >
      {children}
    </motion.div>
  );
}

/** A number that counts up to its value the first time it is seen. */
export function CountUp({ value, suffix = "", className }: { value: number; suffix?: string; className?: string }) {
  const ref = useRef<HTMLSpanElement>(null);
  const seen = useInView(ref, { once: true });
  const calm = useReducedMotion();
  const [shown, setShown] = useState(0);
  useEffect(() => {
    if (!seen || calm) return;
    const c = animate(0, value, { duration: 0.45, ease, onUpdate: (v) => setShown(Math.round(v)) });
    return () => c.stop();
  }, [seen, value, calm]);
  return <span ref={ref} className={cn("tabular", className)}>{(calm ? value : shown).toLocaleString()}{suffix}</span>;
}

/* ---------- small pieces ---------- */

export function Pill({ children, tone = "default", live, className }: {
  children: ReactNode; tone?: "default" | "live" | "warn" | "bad" | "lime"; live?: boolean; className?: string;
}) {
  const dot = { default: "bg-muted-foreground", live: "bg-primary", warn: "bg-amber", bad: "bg-rose", lime: "bg-lime" }[tone];
  return (
    <span className={cn("inline-flex items-center gap-1.5 rounded-full border bg-card/70 px-2.5 py-0.5 text-xs font-medium text-muted-foreground backdrop-blur", className)}>
      <span className={cn("size-1.5 rounded-full", dot, live && "live-dot")} />
      {children}
    </span>
  );
}

const KIND_LABEL: Record<string, string> = { data_access: "data access" };
export function Kind({ kind }: { kind: string }) {
  return (
    <span className="inline-flex shrink-0 items-center gap-1 font-mono text-[10.5px] font-semibold uppercase tracking-wider"
      style={{ color: `var(--k-${kind}, var(--muted-foreground))` }}>
      <span className="size-1.5 rounded-full" style={{ background: `var(--k-${kind}, var(--muted-foreground))` }} />
      {KIND_LABEL[kind] ?? kind}
    </span>
  );
}

export const OP_WORD: Record<string, string> = {
  SUPERSEDE: "replacement", CONTRADICT: "contradiction", UPDATE: "correction", ARCHIVE: "retirement",
  ADD: "addition", MERGE: "merge", NOOP: "no change",
};
export function Op({ op }: { op: string }) {
  const tone = op === "CONTRADICT" ? "text-rose bg-rose/10 ring-rose/20"
    : op === "SUPERSEDE" || op === "ARCHIVE" ? "text-amber bg-amber/10 ring-amber/20"
    : "text-primary bg-primary/10 ring-primary/20";
  return <span className={cn("rounded-md px-1.5 py-0.5 font-mono text-[10.5px] font-semibold uppercase tracking-wider ring-1", tone)}>{OP_WORD[op] ?? op}</span>;
}

export function Eyebrow({ children, className }: { children: ReactNode; className?: string }) {
  return <div className={cn("font-mono text-[10.5px] font-medium uppercase tracking-[0.12em] text-muted-foreground", className)}>{children}</div>;
}

/** The top of every page: a compact title, a one-line explanation, and the page's controls. */
export function PageHead({ eyebrow, title, lede, children }: { eyebrow?: string; title: ReactNode; lede?: ReactNode; children?: ReactNode }) {
  return (
    <div className="mb-6 border-b pb-4">
      {eyebrow && <Eyebrow className="mb-1.5">{eyebrow}</Eyebrow>}
      <h1 className="text-balance text-2xl font-semibold tracking-tight">{title}</h1>
      {lede && <p className="mt-1 max-w-3xl text-pretty text-sm text-muted-foreground">{lede}</p>}
      {children}
    </div>
  );
}

/** Where a source lives, shown under its title: a link for a web address, plain text for a
 *  file path (browsers will not open local files from a page). */
export function SourcePath({ uri, title }: { uri: string; title?: string | null }) {
  if (!uri || uri === title) return null;
  if (/^https?:\/\//i.test(uri)) {
    return (
      <a href={uri} target="_blank" rel="noreferrer" className="mt-0.5 block break-all underline-offset-2 hover:text-foreground hover:underline">
        {uri}
      </a>
    );
  }
  return <span className="mt-0.5 block break-all">{uri}</span>;
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="rounded-lg border border-dashed px-6 py-8 text-center text-sm text-muted-foreground">{children}</div>;
}

export function Loading({ lines = 3 }: { lines?: number }) {
  return (
    <div className="space-y-3">
      {Array.from({ length: lines }).map((_, i) => (
        <div key={i} className="h-4 animate-pulse rounded bg-muted" style={{ width: `${90 - i * 17}%` }} />
      ))}
    </div>
  );
}

/* ---------- text ---------- */

export function ago(iso?: string | null): string {
  if (!iso) return "never";
  const s = (Date.now() - Date.parse(iso)) / 1000;
  if (s < 90) return "just now";
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  if (s < 172800) return "yesterday";
  return String(iso).slice(0, 10);
}

export const who = (s?: string | null) => (s ?? "").replace(/^human:/, "");

/** Unit text: plain, with `inline code` set as code. */
export function Prose({ text, className }: { text: string; className?: string }) {
  const parts = text.split(/(`[^`\n]+`)/g);
  return (
    <span className={cn("whitespace-pre-wrap", className)}>
      {parts.map((p, i) => p.startsWith("`") && p.endsWith("`") && p.length > 2
        ? <code key={i} className="rounded bg-muted px-1 py-0.5 font-mono text-[0.9em]">{p.slice(1, -1)}</code>
        : <span key={i}>{p}</span>)}
    </span>
  );
}

/** Word-level difference between two texts. */
export function Diff({ a, b }: { a: string; b: string }) {
  const split = (t: string) => t.split(/(\s+)/);
  const A = split(a), B = split(b), n = A.length, m = B.length;
  if (n * m > 300000) return <span className="whitespace-pre-wrap">{b}</span>;
  const dp = Array.from({ length: n + 1 }, () => new Uint16Array(m + 1));
  for (let i = n - 1; i >= 0; i--) for (let j = m - 1; j >= 0; j--)
    dp[i][j] = A[i] === B[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1]);
  const out: ReactNode[] = [];
  let i = 0, j = 0, k = 0;
  while (i < n && j < m) {
    if (A[i] === B[j]) { out.push(<span key={k++}>{A[i]}</span>); i++; j++; }
    else if (dp[i + 1][j] >= dp[i][j + 1]) out.push(<del key={k++} className="mr-0.5 rounded bg-rose/15 px-0.5 text-rose line-through decoration-rose/60">{A[i++]}</del>);
    else out.push(<ins key={k++} className="rounded bg-lime/25 px-0.5 font-medium no-underline">{B[j++]}</ins>);
  }
  while (i < n) out.push(<del key={k++} className="mr-0.5 rounded bg-rose/15 px-0.5 text-rose line-through">{A[i++]}</del>);
  while (j < m) out.push(<ins key={k++} className="rounded bg-lime/25 px-0.5 font-medium no-underline">{B[j++]}</ins>);
  return <span className="whitespace-pre-wrap leading-relaxed">{out}</span>;
}
