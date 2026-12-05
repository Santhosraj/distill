"use client";

import { motion } from "motion/react";
import { type ReactNode, useState } from "react";
import { Empty, Loading, PageHead, Prose } from "@/components/bits";
import { useApi } from "@/lib/api";
import { cn } from "@/lib/utils";

/** Just enough Markdown for the digest: headings, bullets, emphasis, inline code. */
function Md({ text }: { text: string }) {
  const out: ReactNode[] = [];
  let list: string[] = [];
  const flush = () => {
    if (list.length) {
      out.push(<ul key={out.length} className="mb-5 space-y-1.5">{list.map((l, i) => (
        <li key={i} className="flex gap-2.5 text-[15px] leading-relaxed"><span className="mt-2.5 size-1.5 shrink-0 rounded-full bg-primary" /><Inline t={l} /></li>
      ))}</ul>);
      list = [];
    }
  };
  for (const line of text.split(/\r?\n/)) {
    const h = line.match(/^(#{1,3})\s+(.*)$/);
    const b = line.match(/^\s*[-*]\s+(.*)$/);
    if (b) { list.push(b[1]); continue; }
    flush();
    if (h) {
      const lvl = h[1].length;
      out.push(lvl === 1
        ? <h2 key={out.length} className="mb-4 mt-2 text-2xl font-semibold tracking-tight">{h[2]}</h2>
        : <h3 key={out.length} className={cn("mb-3 mt-8 font-semibold tracking-tight", lvl === 2 ? "text-lg" : "text-base")}>{h[2]}</h3>);
    } else if (line.trim()) {
      out.push(<p key={out.length} className="mb-4 text-[15px] leading-relaxed text-muted-foreground"><Inline t={line} /></p>);
    }
  }
  flush();
  return <>{out}</>;
}

function Inline({ t }: { t: string }) {
  return (
    <span>
      {t.split(/(\*\*[^*]+\*\*)/g).map((p, i) => p.startsWith("**") && p.endsWith("**")
        ? <strong key={i} className="font-semibold text-foreground">{p.slice(2, -2)}</strong>
        : <Prose key={i} text={p} />)}
    </span>
  );
}

const SPANS = [1, 7, 30];

export default function WhatsNew() {
  const [days, setDays] = useState(7);
  const { data, error } = useApi<string>(`/api/digest?days=${days}`);
  return (
    <div className="mx-auto max-w-3xl">
      <PageHead eyebrow="Knowledge" title="What's new" lede="What the curator learned, changed and retired — the digest people get, for any span." />
      <div className="mb-8 inline-flex rounded-full border bg-card p-1">
        {SPANS.map((d) => (
          <button key={d} onClick={() => setDays(d)} className={cn("relative rounded-full px-4 py-1.5 text-sm", days === d ? "text-background" : "text-muted-foreground hover:text-foreground")}>
            {days === d && <motion.span layoutId="span" className="absolute inset-0 rounded-full bg-foreground" transition={{ type: "spring", stiffness: 500, damping: 40 }} />}
            <span className="relative">{d === 1 ? "Today" : `${d} days`}</span>
          </button>
        ))}
      </div>
      {error ? <Empty>{String(error.message)}</Empty> : data == null ? <Loading lines={8} /> : !String(data).trim() ? <Empty>Nothing new.</Empty> : (
        <motion.article key={days} initial={{ opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }} className="rounded-3xl border bg-card p-6 md:p-10">
          <Md text={String(data)} />
        </motion.article>
      )}
    </div>
  );
}
