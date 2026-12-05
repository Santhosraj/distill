"use client";

import { FileText, Moon, Play, RefreshCw } from "lucide-react";
import { useRouter } from "next/navigation";
import { useTheme } from "next-themes";
import { useEffect, useState } from "react";
import { toast } from "sonner";
import { Kind } from "@/components/bits";
import { NAV } from "@/components/shell";
import {
  Command, CommandDialog, CommandEmpty, CommandGroup, CommandInput, CommandItem, CommandList, CommandSeparator,
} from "@/components/ui/command";
import { api, send, type Unit } from "@/lib/api";

/** ⌘K: jump anywhere, find any unit, run the factory. */
export function Palette({ open, onOpenChange, reviewer }: { open: boolean; onOpenChange: (o: boolean) => void; reviewer: boolean }) {
  const router = useRouter();
  const { resolvedTheme, setTheme } = useTheme();
  const [q, setQ] = useState("");
  const [hits, setHits] = useState<(Unit & { similarity: number })[]>([]);

  useEffect(() => {
    const term = q.trim();
    if (term.length < 2) return;
    let live = true;
    const t = setTimeout(() => {
      api<(Unit & { similarity: number })[]>(`/api/search?q=${encodeURIComponent(term)}&k=6`)
        .then((r) => live && setHits(r)).catch(() => live && setHits([]));
    }, 180);
    return () => { live = false; clearTimeout(t); };
  }, [q]);

  const shown = q.trim().length >= 2 ? hits : [];
  const setOpen = (o: boolean) => {
    if (!o) { setQ(""); setHits([]); }
    onOpenChange(o);
  };
  const go = (href: string) => { setOpen(false); router.push(href); };
  const run = (job: "sleep" | "ingest") => {
    setOpen(false);
    send<{ status: string }>(`/api/${job}`).then((r) => toast.success(r.status)).catch((e) => toast.error(String(e.message)));
  };

  return (
    <CommandDialog open={open} onOpenChange={setOpen} title="Search distill" description="Jump to a page, find knowledge, run the factory">
      <Command loop>
      <CommandInput placeholder="Search knowledge or jump to…" value={q} onValueChange={setQ} />
      <CommandList>
        <CommandEmpty>Nothing matches. Press Enter on “Ask” to ask the question instead.</CommandEmpty>
        {shown.length > 0 && (
          <CommandGroup heading="Knowledge">
            {shown.map((h) => (
              <CommandItem key={h.id} value={`unit ${h.id} ${h.title} ${q}`} onSelect={() => go(`/unit/?id=${h.id}`)}>
                <FileText className="size-4 text-muted-foreground" />
                <span className="flex-1 truncate">{h.title}</span>
                <Kind kind={h.kind} />
              </CommandItem>
            ))}
          </CommandGroup>
        )}
        {q.trim().length > 3 && (
          <CommandGroup heading="Ask">
            <CommandItem value={`ask ${q}`} onSelect={() => go(`/ask/?q=${encodeURIComponent(q.trim())}`)}>
              <span className="text-muted-foreground">Ask:</span> <span className="truncate">{q}</span>
            </CommandItem>
          </CommandGroup>
        )}
        {NAV.map((g) => (
          <CommandGroup key={g.group} heading={g.group}>
            {g.items.map((it) => (
              <CommandItem key={it.href} value={`${g.group} ${it.label}`} onSelect={() => go(it.href)}>
                <it.icon className="size-4 text-muted-foreground" />{it.label}
              </CommandItem>
            ))}
          </CommandGroup>
        ))}
        <CommandSeparator />
        <CommandGroup heading="Do">
          {reviewer && <CommandItem value="run sleep curate now" onSelect={() => run("sleep")}><Play className="size-4" />Curate now (sleep)</CommandItem>}
          {reviewer && <CommandItem value="read sources ingest now" onSelect={() => run("ingest")}><RefreshCw className="size-4" />Read the sources now</CommandItem>}
          <CommandItem value="theme dark light" onSelect={() => { setTheme(resolvedTheme === "dark" ? "light" : "dark"); setOpen(false); }}>
            <Moon className="size-4" />Switch theme
          </CommandItem>
        </CommandGroup>
      </CommandList>
      </Command>
    </CommandDialog>
  );
}
