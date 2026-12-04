"use client";

import { ChevronLeft, ChevronRight } from "lucide-react";
import { useState } from "react";
import { Empty, Kind, Loading, PageHead } from "@/components/bits";
import { UnitList } from "@/components/unit-list";
import { Button } from "@/components/ui/button";
import { type Status, type Summary, useApi } from "@/lib/api";
import { cn } from "@/lib/utils";

// Briefs are per-topic summaries; they live on topic pages, not in the catalog.
const KINDS = ["fact", "procedure", "data_access", "decision", "glossary"];
const PER = 30;

export default function All() {
  const [kind, setKind] = useState<string | null>(null);
  const [page, setPage] = useState(0);
  const { data: status } = useApi<Status>("/api/status");
  const qs = new URLSearchParams({ offset: String(page * PER), limit: String(PER), ...(kind ? { kind } : {}) });
  const { data, error } = useApi<{ total: number; offset: number; units: Summary[] }>(`/api/catalog?${qs}`, { keepPreviousData: true });
  const pages = data ? Math.max(1, Math.ceil(data.total / PER)) : 1;
  const byKind = status?.active_units_by_kind ?? {};

  return (
    <>
      <PageHead eyebrow="Knowledge" title="All units" lede="Every active unit you can read. Each one cites its sources and keeps its full history." />
      <div className="mb-5 flex flex-wrap gap-1.5">
        {[null, ...KINDS].map((k) => (
          <button key={k ?? "all"} onClick={() => { setKind(k); setPage(0); }}
            className={cn("inline-flex items-center gap-2 rounded-full border px-3 py-1.5 text-xs transition",
              kind === k ? "border-foreground bg-foreground text-background [&_*]:!text-background" : "bg-card hover:border-foreground/30")}>
            {k ? <Kind kind={k} /> : <span className="font-medium">All</span>}
            <span className="font-mono tabular opacity-60">{k ? byKind[k] ?? 0 : KINDS.reduce((a, k) => a + (byKind[k] ?? 0), 0)}</span>
          </button>
        ))}
      </div>
      {error ? <Empty>{String(error.message)}</Empty> : !data ? <Loading lines={8} /> : data.units.length === 0 ? <Empty>No units of this kind yet.</Empty> : (
        <>
          <UnitList units={data.units} />
          <div className="mt-6 flex items-center justify-between">
            <span className="font-mono text-xs text-muted-foreground">{data.offset + 1}–{data.offset + data.units.length} of {data.total}</span>
            <div className="flex items-center gap-1">
              <Button variant="outline" size="icon-sm" disabled={page === 0} onClick={() => setPage((p) => p - 1)} aria-label="Previous page"><ChevronLeft /></Button>
              <span className="px-2 font-mono text-xs tabular">{page + 1} / {pages}</span>
              <Button variant="outline" size="icon-sm" disabled={page + 1 >= pages} onClick={() => setPage((p) => p + 1)} aria-label="Next page"><ChevronRight /></Button>
            </div>
          </div>
        </>
      )}
    </>
  );
}
