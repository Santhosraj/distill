"use client";

import { ArrowRight, ArrowUpRight, BookCheck, Bot, Database, FileText, Moon, Play, ShieldAlert, Sparkles } from "lucide-react";
import { motion } from "motion/react";
import Link from "next/link";
import { toast } from "sonner";
import { ago, CountUp, Empty, Eyebrow, Kind, Loading, Op, OP_WORD, Pill, Reveal, who } from "@/components/bits";
import { Button } from "@/components/ui/button";
import { type Inbox, type Me, send, type Status, type Topic, useApi } from "@/lib/api";
import { cn } from "@/lib/utils";

const STAGES = ["extract", "consolidate", "review", "brief", "rehearse", "prune"];

function Hero({ me, status, inbox }: { me?: Me; status?: Status; inbox?: Inbox }) {
  const auto = inbox?.auto ?? status?.auto;
  const running = auto?.running ?? status?.job?.running;
  return (
    <section className="relative mb-12">
      <Reveal>
        <div className="mb-5 flex flex-wrap items-center gap-2">
          <Pill tone={running ? "live" : auto?.enabled ? "lime" : "default"} live={!!running}>
            {running ? `${running} in progress` : auto?.enabled ? "curating on its own" : "manual mode"}
          </Pill>
          {auto?.last_sleep_at && <Pill>last sleep {ago(auto.last_sleep_at)}</Pill>}
          {status?.retention_regression_open && <Pill tone="bad">retention check failed</Pill>}
        </div>
      </Reveal>
      <Reveal i={1}>
        <h1 className="max-w-4xl text-balance text-5xl font-semibold leading-[1.02] tracking-[-0.035em] md:text-7xl">
          What <span className="text-gradient">{me?.org ?? "your organization"}</span> knows,
          <br className="hidden md:block" /> kept true while it sleeps.
        </h1>
      </Reveal>
      <Reveal i={2}>
        <p className="mt-5 max-w-2xl text-pretty text-lg text-muted-foreground">
          distill reads your sources, curates them into cited knowledge overnight, and serves it to every agent your
          people use. You only step in for the calls that need a person.
        </p>
      </Reveal>
      <Reveal i={3} className="mt-7 flex flex-wrap gap-2">
        <Link href="/review/" className="inline-flex h-10 items-center gap-2 rounded-full bg-foreground px-5 text-sm font-medium text-background transition hover:gap-3">
          {inbox?.review ? `Decide ${inbox.review} waiting change${inbox.review === 1 ? "" : "s"}` : "Open the review queue"}
          <ArrowRight className="size-4" />
        </Link>
        <Link href="/ask/" className="inline-flex h-10 items-center gap-2 rounded-full border bg-card/70 px-5 text-sm font-medium backdrop-blur transition hover:border-primary/40">
          Ask the knowledge
        </Link>
      </Reveal>
    </section>
  );
}

function Stat({ label, value, hint, i, accent }: { label: string; value?: number; hint?: string; i: number; accent?: boolean }) {
  return (
    <Reveal i={i} className={cn("group relative overflow-hidden rounded-2xl border bg-card p-5 transition hover:-translate-y-0.5 hover:shadow-lg hover:shadow-primary/5",
      accent && "border-primary/30")}>
      <Eyebrow>{label}</Eyebrow>
      <div className="mt-3 text-4xl font-semibold tracking-tight">
        {value === undefined ? <span className="text-muted-foreground/40">—</span> : <CountUp value={value} />}
      </div>
      {hint && <div className="mt-1 text-xs text-muted-foreground">{hint}</div>}
      {accent && <div className="absolute -right-8 -top-8 size-24 rounded-full bg-primary/15 blur-2xl" />}
    </Reveal>
  );
}

function Flow({ status, running }: { status?: Status; running?: string | null }) {
  const nodes = [
    { icon: FileText, label: "Sources", value: status?.documents.live, sub: "documents read" },
    { icon: Database, label: "Buffer", value: status?.buffer_chunks.pending ?? 0, sub: "waiting to curate" },
    { icon: Moon, label: "Curator", value: undefined, sub: "sleep cycle" },
    { icon: BookCheck, label: "Knowledge", value: status?.units_by_status.active, sub: "active units" },
    { icon: Bot, label: "Agents", value: status?.answers?.n ?? 0, sub: "questions answered" },
  ];
  return (
    <Reveal className="relative mb-12 overflow-hidden rounded-3xl border bg-card p-6 md:p-8">
      <div className="bg-lines mask-fade-b absolute inset-0 opacity-60" />
      <div className="relative">
        <div className="mb-6 flex items-end justify-between gap-4">
          <div>
            <Eyebrow>The factory, live</Eyebrow>
            <h2 className="mt-2 text-2xl font-semibold tracking-tight">Wake reads. Sleep curates. Agents use it.</h2>
          </div>
          <Link href="/factory/" className="hidden items-center gap-1 text-sm text-muted-foreground hover:text-foreground md:inline-flex">
            Details <ArrowUpRight className="size-4" />
          </Link>
        </div>
        <div className="grid grid-cols-2 gap-3 md:flex md:items-stretch md:gap-0">
          {nodes.map((n, i) => (
            <div key={n.label} className={cn("contents md:flex md:flex-1 md:items-center", i === 2 && "col-span-2")}>
              <motion.div whileHover={{ y: -3 }}
                className={cn("relative z-10 flex-1 rounded-2xl border bg-background/80 p-4 backdrop-blur md:min-w-0",
                  i === 2 && "col-span-2 border-primary/40 bg-primary/[0.06] md:flex-[1.6]")}>
                <div className="flex items-center gap-2 text-sm font-medium">
                  <n.icon className={cn("size-4", i === 2 ? "text-primary" : "text-muted-foreground")} />
                  {n.label}
                  {i === 2 && running && <span className="ml-auto size-2 rounded-full bg-primary live-dot" />}
                </div>
                {i === 2 ? (
                  <div className="mt-3 flex flex-wrap gap-1">
                    {STAGES.map((s, k) => (
                      <motion.span key={s} initial={{ opacity: 0, scale: 0.9 }} whileInView={{ opacity: 1, scale: 1 }}
                        viewport={{ once: true }} transition={{ delay: 0.2 + k * 0.06 }}
                        className={cn("rounded-md border bg-card px-1.5 py-0.5 font-mono text-[10.5px]",
                          running === "sleep" && "border-primary/40 text-primary")}>{s}</motion.span>
                    ))}
                  </div>
                ) : (
                  <div className="mt-2 text-2xl font-semibold tracking-tight">
                    {n.value === undefined ? "—" : <CountUp value={n.value} />}
                  </div>
                )}
                <div className="mt-1 text-xs text-muted-foreground">{n.sub}</div>
              </motion.div>
              {i < nodes.length - 1 && (
                <svg aria-hidden className="hidden h-4 w-full max-w-12 shrink md:block" viewBox="0 0 48 16" preserveAspectRatio="none">
                  <line x1="0" y1="8" x2="48" y2="8" stroke="var(--primary)" strokeOpacity=".55" strokeWidth="2" className="flowing" />
                </svg>
              )}
            </div>
          ))}
        </div>
      </div>
    </Reveal>
  );
}

function NeedsYou({ inbox }: { inbox?: Inbox }) {
  if (!inbox) return <Loading lines={4} />;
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
          <Link href={c.href} className="group flex h-full flex-col rounded-2xl border bg-card p-5 transition hover:-translate-y-0.5 hover:border-foreground/20 hover:shadow-lg">
            <div className="flex items-center justify-between">
              <span className="text-sm font-medium">{c.title}</span>
              <span className={cn("grid min-w-7 place-items-center rounded-full px-2 py-0.5 font-mono text-xs font-semibold tabular",
                c.n ? { primary: "bg-primary text-primary-foreground", rose: "bg-rose text-white", amber: "bg-amber text-black", teal: "bg-teal text-black" }[c.tone] : "bg-muted text-muted-foreground")}>{c.n}</span>
            </div>
            <p className="mt-3 line-clamp-2 flex-1 text-sm text-muted-foreground">{c.body}</p>
            <ArrowRight className="mt-4 size-4 text-muted-foreground transition group-hover:translate-x-1 group-hover:text-foreground" />
          </Link>
        </Reveal>
      ))}
    </div>
  );
}

function Automatic({ inbox }: { inbox?: Inbox }) {
  const items = inbox?.automatic ?? [];
  return (
    <section>
      <div className="mb-4 flex items-end justify-between">
        <div>
          <Eyebrow>Applied on its own this week</Eyebrow>
          <h2 className="mt-2 text-xl font-semibold tracking-tight">Check after the fact</h2>
        </div>
      </div>
      {!inbox ? <Loading /> : items.length === 0 ? <Empty>Nothing applied automatically this week.</Empty> : (
        <ul className="divide-y overflow-hidden rounded-2xl border bg-card">
          {items.slice(0, 8).map((a, i) => (
            <motion.li key={a.id} initial={{ opacity: 0, x: -8 }} whileInView={{ opacity: 1, x: 0 }} viewport={{ once: true }}
              transition={{ delay: i * 0.04 }}>
              <Link href={a.unit ? `/unit/?id=${a.unit.id}` : "/review/"} className="flex items-center gap-3 px-4 py-3 transition hover:bg-muted/50">
                <Op op={a.op} />
                <span className="min-w-0 flex-1 truncate text-sm">{a.unit?.title ?? a.rationale}</span>
                {a.unit && <Kind kind={a.unit.kind} />}
                <span className="hidden w-24 text-right font-mono text-[11px] text-muted-foreground sm:block">{ago(a.at)}</span>
              </Link>
            </motion.li>
          ))}
        </ul>
      )}
    </section>
  );
}

function Topics() {
  const { data } = useApi<Topic[]>("/api/topics");
  if (!data?.length) return null;
  const row = data.slice(0, 24);
  return (
    <section className="mask-fade-x -mx-5 overflow-hidden py-2 md:-mx-10">
      <div className="marquee flex w-max gap-2">
        {[...row, ...row].map((t, i) => (
          <Link key={`${t.topic}-${i}`} href={`/topic/?t=${encodeURIComponent(t.topic)}`}
            className="flex items-center gap-2 rounded-full border bg-card px-4 py-2 text-sm transition hover:border-primary/50 hover:text-primary">
            {t.has_brief && <Sparkles className="size-3.5 text-primary" />}
            {t.topic}
            <span className="font-mono text-[11px] text-muted-foreground">{t.units}</span>
          </Link>
        ))}
      </div>
    </section>
  );
}

function Controls({ me, status }: { me?: Me; status?: Status }) {
  if (!me?.reviewer) return null;
  const busy = status?.auto?.running ?? status?.job?.running;
  const run = (job: "sleep" | "ingest") =>
    send<{ status: string }>(`/api/${job}`).then((r) => toast.success(r.status)).catch((e) => toast.error(String(e.message)));
  return (
    <div className="flex flex-wrap gap-2">
      <Button variant="outline" size="sm" disabled={!!busy} onClick={() => run("ingest")}>Read sources now</Button>
      <Button size="sm" disabled={!!busy} onClick={() => run("sleep")}><Play className="size-3.5" />Curate now</Button>
    </div>
  );
}

export default function Overview() {
  const { data: me } = useApi<Me>("/api/me");
  const { data: inbox } = useApi<Inbox>("/api/inbox", { refreshInterval: 20000 });
  const { data: status } = useApi<Status>("/api/status", { refreshInterval: 15000 });
  const reviewRate = status?.answers?.answered_rate;
  return (
    <>
      <Hero me={me} status={status} inbox={inbox} />
      <div className="mb-12 grid grid-cols-2 gap-3 lg:grid-cols-4">
        <Stat i={0} label="Active knowledge" value={status?.units_by_status.active} hint="cited, versioned units" accent />
        <Stat i={1} label="Waiting for you" value={inbox?.review} hint="changes held for review" />
        <Stat i={2} label="Sources read" value={status?.documents.live} hint={`${(status?.buffer_chunks.consolidated ?? 0).toLocaleString()} passages curated`} />
        <Stat i={3} label="Answered, %" value={reviewRate == null ? undefined : Math.round(reviewRate * 100)}
          hint={status?.answers?.n ? `of ${status.answers.n.toLocaleString()} questions from agents` : "no questions from agents yet"} />
      </div>
      <Flow status={status} running={inbox?.auto?.running ?? status?.job?.running} />
      <section className="mb-12">
        <div className="mb-4 flex flex-wrap items-end justify-between gap-3">
          <div>
            <Eyebrow>Needs a person</Eyebrow>
            <h2 className="mt-2 text-xl font-semibold tracking-tight">Your part</h2>
          </div>
          <Controls me={me} status={status} />
        </div>
        <NeedsYou inbox={inbox} />
      </section>
      <div className="mb-12"><Topics /></div>
      <Automatic inbox={inbox} />
      {inbox?.auto?.last_error && (
        <Reveal className="mt-8 flex items-start gap-3 rounded-2xl border border-rose/30 bg-rose/5 p-4 text-sm">
          <ShieldAlert className="mt-0.5 size-4 shrink-0 text-rose" />
          <div><div className="font-medium">The last automatic run failed</div><div className="mt-1 font-mono text-xs text-muted-foreground">{inbox.auto.last_error}</div></div>
        </Reveal>
      )}
      <p className="mt-16 text-center font-mono text-[11px] text-muted-foreground">
        signed in as {who(me?.name)} · press <kbd className="rounded border px-1">⌘K</kbd> anywhere
      </p>
    </>
  );
}
