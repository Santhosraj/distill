"use client";

import { Send } from "lucide-react";
import { useRouter } from "next/navigation";
import { type FormEvent, useState } from "react";
import { toast } from "sonner";
import { mutate } from "swr";
import { Eyebrow, Kind, PageHead, Prose } from "@/components/bits";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { type Me, send, useApi } from "@/lib/api";
import { cn } from "@/lib/utils";

const KINDS = [
  ["fact", "Something that is true"],
  ["procedure", "How to do something"],
  ["data_access", "Where data lives, how to get it"],
  ["decision", "What was decided, and why"],
  ["glossary", "What a term means here"],
] as const;

export default function Write() {
  const router = useRouter();
  const { data: me } = useApi<Me>("/api/me");
  const [kind, setKind] = useState<string>("fact");
  const [title, setTitle] = useState("");
  const [body, setBody] = useState("");
  const [topics, setTopics] = useState("");
  const [acl, setAcl] = useState("everyone");
  const [busy, setBusy] = useState(false);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    try {
      const r = await send<{ id: string; status: string; needs_review: boolean; unit: { id: string } | null }>("/api/units", {
        title, body, kind, topics: topics.split(",").map((t) => t.trim()).filter(Boolean),
        acl: acl.split(",").map((g) => g.trim()).filter(Boolean),
      });
      mutate("/api/inbox");
      if (r.status === "applied" && r.unit) { toast.success("Published."); router.push(`/unit/?id=${r.unit.id}`); }
      else { toast.success("Sent for review."); router.push(`/review/?c=${r.id}`); }
    } catch (err) { toast.error((err as Error).message); } finally { setBusy(false); }
  };

  return (
    <>
      <PageHead eyebrow="Knowledge" title="Write it down" lede="Add what you know directly. It goes through the same review as everything the curator writes, and you become its owner." />
      <form onSubmit={submit} className="grid gap-8 lg:grid-cols-[1fr_340px]">
        <div className="space-y-5">
          <div>
            <Eyebrow className="mb-2">Kind</Eyebrow>
            <div className="grid gap-2 sm:grid-cols-2 xl:grid-cols-3">
              {KINDS.map(([k, hint]) => (
                <button type="button" key={k} onClick={() => setKind(k)}
                  className={cn("rounded-xl border bg-card p-3 text-left transition", kind === k ? "border-primary ring-2 ring-primary/20" : "hover:border-foreground/20")}>
                  <Kind kind={k} />
                  <div className="mt-1 text-xs text-muted-foreground">{hint}</div>
                </button>
              ))}
            </div>
          </div>
          <div>
            <Eyebrow className="mb-2">Title</Eyebrow>
            <Input value={title} onChange={(e) => setTitle(e.target.value)} required placeholder="A short, findable title" className="h-11 bg-card text-base" />
          </div>
          <div>
            <Eyebrow className="mb-2">Body</Eyebrow>
            <Textarea value={body} onChange={(e) => setBody(e.target.value)} required placeholder="Say it plainly. Use `code` for names of systems, tables and commands."
              className="min-h-64 bg-card text-[15px] leading-relaxed" />
          </div>
          <div className="grid gap-4 sm:grid-cols-2">
            <div>
              <Eyebrow className="mb-2">Topics</Eyebrow>
              <Input value={topics} onChange={(e) => setTopics(e.target.value)} placeholder="comma, separated" className="bg-card" />
            </div>
            <div>
              <Eyebrow className="mb-2">Who can read it</Eyebrow>
              <Input value={acl} onChange={(e) => setAcl(e.target.value)} placeholder="everyone" className="bg-card" />
            </div>
          </div>
          <Button type="submit" size="lg" disabled={busy || !title.trim() || !body.trim()}><Send />{busy ? "Sending…" : "Submit"}</Button>
        </div>
        <aside className="lg:sticky lg:top-8 lg:self-start">
          <Eyebrow className="mb-2">Preview</Eyebrow>
          <div className="rounded-2xl border bg-card p-5">
            <Kind kind={kind} />
            <div className="mt-2 text-lg font-semibold tracking-tight">{title || <span className="text-muted-foreground/50">Title</span>}</div>
            <div className="mt-2 text-sm leading-relaxed text-muted-foreground">{body ? <Prose text={body} /> : "Body"}</div>
            <div className="mt-4 font-mono text-[10.5px] text-muted-foreground">owner: {me?.name.replace(/^human:/, "") ?? "you"} · readable by {acl || "everyone"}</div>
          </div>
        </aside>
      </form>
    </>
  );
}
