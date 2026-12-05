"use client";

import { Empty, Loading, PageHead } from "@/components/bits";
import { summarize, UnitList } from "@/components/unit-list";
import { type Unit, useApi } from "@/lib/api";

export default function Stale() {
  const { data, error } = useApi<(Unit & { overdue_days: number })[]>("/api/stale");
  return (
    <>
      <PageHead eyebrow="Oversee" title="Needs re-confirming"
        lede="Knowledge past its review date. Its owner (or a reviewer) opens it and confirms it is still true, corrects it, or retires it." />
      {error ? <Empty>{String(error.message)}</Empty> : !data ? <Loading lines={6} /> : data.length === 0 ? <Empty>Everything is within its review date.</Empty> : (
        <UnitList units={data.map(summarize)}
          extra={(u) => u.overdue_days != null && <span className="text-amber">{u.overdue_days} day{u.overdue_days === 1 ? "" : "s"} over</span>} />
      )}
    </>
  );
}
