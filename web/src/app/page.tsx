"use client";

import { ArrowRight, BookCheck, Bot, ChevronRight, Database, FileText, Moon, Play, RefreshCw, ShieldAlert, Sparkles } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";
import { toast } from "sonner";
import { ago, CountUp, Empty, Eyebrow, Kind, Loading, Op, OP_WORD, Pill, Reveal } from "@/components/bits";
import { Button } from "@/components/ui/button";
import { type Inbox, type Me, send, type Status, type Topic, useApi } from "@/lib/api";
import { cn } from "@/lib/utils";

const STAGES = ["extract", "consolidate", "review", "brief", "rehearse", "prune"];

/** Title, state and the actions a reviewer takes most. */
function Header({ me, status, inbox }: { me?: Me; status?: Status; inbox?: Inbox }) {
  const auto = inbox?.auto ?? status?.auto;
  const running = auto?.running ?? status?.job?.running;
  const run = (job: "sleep" | "ingest") =>
    send<{ status: string }>(`/api/${job}`).then((r) => toast.success(r.status)).catch((e) => toast.error(String(e.message)));
  return (
    <div className="mb-6 flex flex-wrap items-end justify-between gap-4 border-b pb-4">
      <div>
        <Eyebrow className="mb-1.5">{me?.org ?? "distill"}</Eyebrow>
        <h1 className="text-2xl font-semibold tracking-tight">Overview</h1>
        <div className="mt-2 flex flex-wrap items-center gap-2">
          <Pill tone={running ? "live" : auto?.enabled ? "lime" : "default"} live={!!running}>
            {running ? `${running} in progress` : auto?.enabled ? "curating on its own" : "manual mode"}
          </Pill>
          {auto?.last_sleep_at && <Pill>last sleep {ago(auto.last_sleep_at)}</Pill>}
          {status?.retention_regression_open && <Pill tone="bad">retention check failed</Pill>}
        </div>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        {me?.reviewer && (
          <>
            <Button variant="outline" size="sm" disabled={!!running} onClick={() => run("ingest")}><RefreshCw className="size-3.5" />Read sources</Button>
            <Button variant="outline" size="sm" disabled={!!running} onClick={() => run("sleep")}><Play className="size-3.5" />Curate now</Button>
          </>
        )}
        <Button size="sm" nativeButton={false} render={<Link href="/review/" />}>
          {inbox?.review ? `Review ${inbox.review} change${inbox.review === 1 ? "" : "s"}` : "Review queue"}
          <ArrowRight className="size-3.5" />
        </Button>
      </div>
    </div>
  );
}

/** What is waiting on a person, most consequential first. */
function NeedsYou({ inbox }: { inbox?: Inbox }) {
  if (!inbox) return <Loading lines={3} />;
  const cards = [
    { href: "/review/", n: inbox.review, title: "Decisions", body: Object.entries(inbox.review_by_op).map(([op, n]) => `${n} ${OP_WORD[op] ?? op}`).join(" · ") || "Nothing waiting", tone: "primary" },
    { href: "/inbox/", n: inbox.reports.length, title: "Agent reports", body: inbox.reports[0]?.text ?? "No one reported anything wrong", tone: "rose" },
    { href: "/inbox/", n: inbox.gaps.length, title: "Unanswered", body: inbox.gaps[0]?.text ?? "Every question found an answer", tone: "amber" },
    { href: "/stale/", n: inbox.stale, title: "Re-confirm", body: inbox.stale ? "Knowledge past its review date" : "Everything is within its review date", tone: "teal" },
  ];
  return (
    <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
      {cards.map((c, i) => (
        <Reveal key={c.title} i={i}>
          <Link href={c.href} className="group flex h-full flex-col rounded-lg border bg-card p-4 transition-colors hover:border-foreground/20">
            <div className="flex items-center justify-between">
              <span className="text-[13px] font-medium">{c.title}</span>
              <span className={cn("grid min-w-6 place-items-center rounded-full px-1.5 py-0.5 font-mono text-[11px] font-semibold tabular",
                c.n ? { primary: "bg-primary text-primary-foreground", rose: "bg-rose text-white", amber: "bg-amber text-black", teal: "bg-teal text-black" }[c.tone] : "bg-muted text-muted-foreground")}>{c.n}</span>
            </div>
            <p className="mt-2 line-clamp-2 flex-1 text-[13px] text-muted-foreground">{c.body}</p>
          </Link>
        </Reveal>
      ))}
    </div>
  );
}

/** The pipeline as one status strip: what was read, what waits, what is known, what agents asked. */
function Pipeline({ status, running }: { status?: Status; running?: string | null }) {
  const rate = status?.answers?.answered_rate;
  const cells = [
    { icon: FileText, label: "Sources read", value: status?.documents.live, sub: `${(status?.buffer_chunks.consolidated ?? 0).toLocaleString()} passages curated` },
    { icon: Database, label: "Waiting to curate", value: status && (status.buffer_chunks.pending ?? 0), sub: "passages in the buffer" },
    { icon: Moon, label: "Curator", value: undefined, sub: "sleep cycle" },
    { icon: BookCheck, label: "Active knowledge", value: status?.units_by_status.active, sub: "cited, versioned units" },
    { icon: Bot, label: "Agent questions", value: status && (status.answers?.n ?? 0), sub: rate == null ? "none yet" : `${Math.round(rate * 100)}% answered` },
  ];
  return (
    <div className="grid grid-cols-2 overflow-hidden rounded-lg border bg-card md:flex">
      {cells.map((c, i) => (
        <div key={c.label} className={cn("relative flex min-w-0 flex-1 items-stretch border-b md:border-b-0", i === 2 && "col-span-2 md:flex-[1.4]")}>
          <div className={cn("min-w-0 flex-1 p-4", i === 2 && "bg-primary/[0.05]")}>
            <div className="flex items-center gap-1.5 text-[12px] text-muted-foreground">
              <c.icon className={cn("size-3.5", i === 2 && "text-primary")} />{c.label}
              {i === 2 && running && <span className="ml-auto size-2 rounded-full bg-primary live-dot" />}
            </div>
            {i === 2 ? (
              <div className="mt-2 flex flex-wrap gap-1">
                {STAGES.map((s) => (
                  <span key={s} className={cn("rounded border bg-background px-1.5 py-0.5 font-mono text-[10.5px]",
                    running === "sleep" && "border-primary/40 text-primary")}>{s}</span>
                ))}
              </div>
            ) : (
              <div className="mt-1.5 text-2xl font-semibold tracking-tight">
                {c.value === undefined ? <span className="text-muted-foreground/40">—</span> : <CountUp value={c.value} />}
              </div>
            )}
            <div className="mt-1 truncate text-[11.5px] text-muted-foreground">{c.sub}</div>
          </div>
          {i < cells.length - 1 && <div className="hidden w-px bg-border md:block" />}
          {i < cells.length - 1 && (
            <ChevronRight aria-hidden className="absolute -right-2 top-1/2 z-10 hidden size-4 -translate-y-1/2 rounded-full border bg-card text-muted-foreground md:block" />
          )}
        </div>
      ))}
    </div>
  );
}

function Section({ title, action, children }: { title: string; action?: ReactNode; children: ReactNode }) {
  return (
    <section>
      <div className="mb-2 flex items-center justify-between">
        <h2 className="text-[13px] font-semibold">{title}</h2>
        {action}
      </div>
      {children}
    </section>
  );
}

function Automatic({ inbox }: { inbox?: Inbox }) {
  const items = inbox?.automatic ?? [];
  return (
    <Section title="Applied automatically this week">
      {!inbox ? <Loading /> : items.length === 0 ? <Empty>Nothing applied automatically this week.</Empty> : (
        <ul className="divide-y overflow-hidden rounded-lg border bg-card">
          {items.slice(0, 10).map((a) => (
            <li key={a.id}>
              <Link href={a.unit ? `/unit/?id=${a.unit.id}` : "/review/"} className="flex items-center gap-3 px-3 py-2 transition-colors hover:bg-muted/50">
                <Op op={a.op} />
                <span className="min-w-0 flex-1 truncate text-[13px]">{a.unit?.title ?? a.rationale}</span>
                {a.unit && <Kind kind={a.unit.kind} />}
                <span className="hidden w-20 text-right font-mono text-[11px] text-muted-foreground sm:block">{ago(a.at)}</span>
              </Link>
            </li>
          ))}
        </ul>
      )}
    </Section>
  );
}

function TopTopics() {
  const { data } = useApi<Topic[]>("/api/topics");
  const top = [...(data ?? [])].sort((a, b) => b.units - a.units).slice(0, 10);
  return (
    <Section title="Largest topics" action={<Link href="/knowledge/" className="text-[12px] text-muted-foreground hover:text-foreground">All topics</Link>}>
      {!data ? <Loading /> : top.length === 0 ? <Empty>No topics yet.</Empty> : (
        <ul className="divide-y overflow-hidden rounded-lg border bg-card">
          {top.map((t) => (
            <li key={t.topic}>
              <Link href={`/topic/?t=${encodeURIComponent(t.topic)}`} className="flex items-center gap-2 px-3 py-2 text-[13px] transition-colors hover:bg-muted/50">
                {t.has_brief ? <Sparkles className="size-3.5 text-primary" /> : <span className="size-3.5" />}
                <span className="min-w-0 flex-1 truncate">{t.topic}</span>
                <span className="font-mono text-[11px] text-muted-foreground tabular">{t.units}</span>
              </Link>
            </li>
          ))}
        </ul>
      )}
    </Section>
  );
}

export default function Overview() {
  const { data: me } = useApi<Me>("/api/me");
  const { data: inbox } = useApi<Inbox>("/api/inbox", { refreshInterval: 20000 });
  const { data: status } = useApi<Status>("/api/status", { refreshInterval: 15000 });
  return (
    <>
      <Header me={me} status={status} inbox={inbox} />
      {inbox?.auto?.last_error && (
        <div className="mb-5 flex items-start gap-3 rounded-lg border border-rose/30 bg-rose/5 p-3 text-sm">
          <ShieldAlert className="mt-0.5 size-4 shrink-0 text-rose" />
          <div><div className="font-medium">The last automatic run failed</div><div className="mt-1 font-mono text-xs text-muted-foreground">{inbox.auto.last_error}</div></div>
        </div>
      )}
      <div className="space-y-6">
        <Section title="Needs a person"><NeedsYou inbox={inbox} /></Section>
        <Section title="Factory" action={<Link href="/factory/" className="text-[12px] text-muted-foreground hover:text-foreground">Details</Link>}>
          <Pipeline status={status} running={inbox?.auto?.running ?? status?.job?.running} />
        </Section>
        <div className="grid gap-6 lg:grid-cols-[1fr_320px]">
          <Automatic inbox={inbox} />
          <TopTopics />
        </div>
      </div>
    </>
  );
}
