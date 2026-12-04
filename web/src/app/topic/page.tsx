"use client";

import { ArrowLeft, Sparkles } from "lucide-react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Suspense, useState } from "react";
import { Empty, Kind, Loading, PageHead, Prose, Reveal } from "@/components/bits";
import { UnitList } from "@/components/unit-list";
import { type Summary, useApi } from "@/lib/api";
import { cn } from "@/lib/utils";

type TopicPage = { topic: string; brief: string | null; units: Summary[] };

function Topic() {
  const t = useSearchParams().get("t") ?? "";
  const [kind, setKind] = useState<string | null>(null);
  const { data, error } = useApi<TopicPage>(t ? `/api/topics/${encodeURIComponent(t)}` : null);
  const kinds = [...new Set((data?.units ?? []).map((u) => u.kind))];
  const units = (data?.units ?? []).filter((u) => !kind || u.kind === kind);

  return (
    <>
      <Link href="/knowledge/" className="mb-6 inline-flex items-center gap-1.5 text-sm text-muted-foreground hover:text-foreground">
        <ArrowLeft className="size-4" />All topics
      </Link>
      <PageHead eyebrow="Topic" title={t || "No topic"} lede={data ? `${data.units.length} unit${data.units.length === 1 ? "" : "s"} of curated knowledge` : undefined} />
      {error ? <Empty>{String(error.message)}</Empty> : !data ? <Loading lines={6} /> : (
        <>
          {data.brief && (
            <Reveal className="relative mb-10 overflow-hidden rounded-3xl border border-primary/30 bg-gradient-to-br from-primary/[0.07] via-card to-teal/[0.06] p-6 md:p-8">
              <div className="mb-3 inline-flex items-center gap-1.5 rounded-full bg-primary/10 px-2.5 py-1 text-xs font-medium text-primary">
                <Sparkles className="size-3.5" />Brief, written overnight
              </div>
              <div className="max-w-3xl text-[15px] leading-relaxed"><Prose text={data.brief} /></div>
            </Reveal>
          )}
          {kinds.length > 1 && (
            <div className="mb-4 flex flex-wrap gap-1.5">
              {[null, ...kinds].map((k) => (
                <button key={k ?? "all"} onClick={() => setKind(k)}
                  className={cn("rounded-full border px-3 py-1 text-xs transition", kind === k ? "border-foreground bg-foreground text-background" : "bg-card hover:border-foreground/30")}>
                  {k ? <Kind kind={k} /> : "All kinds"}
                </button>
              ))}
            </div>
          )}
          {units.length ? <UnitList units={units} /> : <Empty>Nothing here yet.</Empty>}
        </>
      )}
    </>
  );
}

export default function Page() {
  return <Suspense fallback={<Loading />}><Topic /></Suspense>;
}
