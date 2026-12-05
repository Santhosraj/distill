"use client";

import { Bot, Copy, KeyRound, Plus, Trash2 } from "lucide-react";
import { motion } from "motion/react";
import Link from "next/link";
import { type FormEvent, useState } from "react";
import { toast } from "sonner";
import { mutate } from "swr";
import { ago, Empty, Eyebrow, Loading, PageHead, who } from "@/components/bits";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { api, type Caller, type Me, send, useApi } from "@/lib/api";

type Key = { name: string; groups: string[]; source?: string; created_by?: string; created_at?: string; last_used?: string | null; note?: string };
type Agents = { callers: Caller[]; keys: Key[]; mcp_path: string | null };

function Bar({ v, max, tone }: { v: number; max: number; tone: string }) {
  return (
    <div className="h-1.5 w-full overflow-hidden rounded-full bg-muted">
      <motion.div className="h-full rounded-full" style={{ background: tone }} initial={{ width: 0 }} animate={{ width: `${max ? (v / max) * 100 : 0}%` }} transition={{ duration: 0.6 }} />
    </div>
  );
}

function Keys({ keys }: { keys: Key[] }) {
  const [name, setName] = useState("");
  const [groups, setGroups] = useState("everyone");
  const [secret, setSecret] = useState<{ name: string; key: string } | null>(null);

  const issue = async (e: FormEvent) => {
    e.preventDefault();
    try {
      const r = await send<{ name: string; key: string }>("/api/keys", { name: name.trim(), groups: groups.split(",").map((g) => g.trim()).filter(Boolean) });
      setSecret(r); setName(""); mutate("/api/agents");
    } catch (err) { toast.error((err as Error).message); }
  };
  const revoke = async (n: string) => {
    if (!window.confirm(`Revoke the key for ${n}? Agents using it stop working at once.`)) return;
    try { await api(`/api/keys/${encodeURIComponent(n)}`, { method: "DELETE" }); toast.success(`Revoked ${n}.`); mutate("/api/agents"); }
    catch (err) { toast.error((err as Error).message); }
  };

  return (
    <section className="mt-12">
      <Eyebrow className="mb-2">Keys</Eyebrow>
      <h2 className="mb-1 text-xl font-semibold tracking-tight">For agents that can&apos;t sign in</h2>
      <p className="mb-5 text-sm text-muted-foreground">Platforms that support sign-in (Claude Code, claude.ai, Codex) don&apos;t need these. A key reads what its groups can read.</p>
      <form onSubmit={issue} className="mb-4 flex flex-col gap-2 sm:flex-row">
        <Input value={name} onChange={(e) => setName(e.target.value)} placeholder="Agent name, e.g. support-bot" required className="bg-card" />
        <Input value={groups} onChange={(e) => setGroups(e.target.value)} placeholder="Groups, comma separated" className="bg-card sm:max-w-56" />
        <Button type="submit"><Plus />Issue key</Button>
      </form>
      {secret && (
        <motion.div initial={{ opacity: 0, y: -6 }} animate={{ opacity: 1, y: 0 }} className="mb-4 rounded-2xl border border-lime/50 bg-lime/10 p-4">
          <div className="text-sm font-medium">Key for {secret.name} — copy it now, it won&apos;t be shown again.</div>
          <div className="mt-2 flex items-center gap-2">
            <code className="flex-1 truncate rounded-lg bg-card px-3 py-2 font-mono text-xs">{secret.key}</code>
            <Button variant="outline" size="sm" onClick={() => { navigator.clipboard.writeText(secret.key); toast.success("Copied."); }}><Copy />Copy</Button>
          </div>
        </motion.div>
      )}
      {keys.length === 0 ? <Empty>No keys issued.</Empty> : (
        <ul className="divide-y rounded-2xl border bg-card">
          {keys.map((k) => (
            <li key={k.name} className="flex items-center gap-3 px-4 py-3">
              <KeyRound className="size-4 text-muted-foreground" />
              <div className="min-w-0 flex-1">
                <div className="text-sm font-medium">{k.name}</div>
                <div className="font-mono text-[10.5px] text-muted-foreground">
                  {k.groups.join(", ")}{k.source === "config" ? " · from config" : k.created_by ? ` · by ${who(k.created_by)}` : ""}{k.last_used ? ` · used ${ago(k.last_used)}` : ""}
                </div>
              </div>
              {k.source !== "config" && <Button variant="ghost" size="icon-sm" aria-label={`Revoke ${k.name}`} onClick={() => revoke(k.name)}><Trash2 /></Button>}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

export default function AgentsPage() {
  const { data: me } = useApi<Me>("/api/me");
  const { data, error } = useApi<Agents>("/api/agents?days=30", { refreshInterval: 30000 });
  const callers = data?.callers ?? [];
  const maxCalls = Math.max(1, ...callers.map((c) => c.calls + c.questions));

  return (
    <>
      <PageHead eyebrow="Agents" title="Who reads the knowledge"
        lede="Every agent and person that used the factory in the last 30 days: how much, and how often they left without an answer.">
        <Link href="/connect/" className="mt-5 inline-flex h-9 items-center gap-2 rounded-full bg-foreground px-4 text-sm font-medium text-background">Connect another agent</Link>
      </PageHead>
      {error ? <Empty>{String(error.message)}</Empty> : !data ? <Loading lines={6} /> : callers.length === 0 ? <Empty>No one has used the factory yet.</Empty> : (
        <div className="grid gap-3 md:grid-cols-2">
          {callers.map((c, i) => {
            const rate = c.questions ? c.answered / c.questions : null;
            return (
              <motion.div key={c.name} initial={{ opacity: 0, y: 10 }} animate={{ opacity: 1, y: 0 }} transition={{ delay: i * 0.03 }}
                className="rounded-2xl border bg-card p-5">
                <div className="flex items-center gap-3">
                  <span className="grid size-9 place-items-center rounded-xl bg-gradient-to-br from-primary/20 to-teal/20"><Bot className="size-4" /></span>
                  <div className="min-w-0 flex-1">
                    <div className="truncate font-medium">{who(c.name)}</div>
                    <div className="font-mono text-[10.5px] text-muted-foreground">last seen {ago(c.last_seen)}</div>
                  </div>
                  <div className="text-right">
                    <div className="text-xl font-semibold tabular">{c.calls + c.questions}</div>
                    <div className="font-mono text-[10px] text-muted-foreground">uses</div>
                  </div>
                </div>
                <div className="mt-4"><Bar v={c.calls + c.questions} max={maxCalls} tone="var(--primary)" /></div>
                <div className="mt-4 grid grid-cols-3 gap-2 text-center">
                  {[["asked", c.questions], ["answered", rate == null ? "—" : `${Math.round(rate * 100)}%`], ["reported", c.flags]].map(([k, v]) => (
                    <div key={k as string} className="rounded-lg bg-muted/50 py-2">
                      <div className="text-sm font-semibold tabular">{v}</div>
                      <div className="font-mono text-[10px] text-muted-foreground">{k}</div>
                    </div>
                  ))}
                </div>
                {Object.keys(c.actions).length > 0 && (
                  <div className="mt-3 flex flex-wrap gap-1">
                    {Object.entries(c.actions).sort((a, b) => b[1] - a[1]).slice(0, 6).map(([a, n]) => (
                      <span key={a} className="rounded-md border px-1.5 py-0.5 font-mono text-[10.5px] text-muted-foreground">{a} ×{n}</span>
                    ))}
                  </div>
                )}
              </motion.div>
            );
          })}
        </div>
      )}
      {me?.reviewer && data && <Keys keys={data.keys} />}
    </>
  );
}
