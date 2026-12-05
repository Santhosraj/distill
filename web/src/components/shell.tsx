"use client";

import {
  Activity, Bot, CircleDot, Clock, Command as CommandIcon, Factory, FileStack, Inbox, LibraryBig, Search,
  type LucideIcon, Menu, MessageSquareText, Moon, Network, PenLine, Plug, Scale, Sparkles, Sun, Workflow,
} from "lucide-react";
import { AnimatePresence, motion } from "motion/react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useTheme } from "next-themes";
import { type ReactNode, useEffect, useState, useSyncExternalStore } from "react";
import { Palette } from "@/components/palette";
import { ease } from "@/components/bits";
import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetTitle } from "@/components/ui/sheet";
import { type Inbox as InboxT, type Me, useApi } from "@/lib/api";
import { cn } from "@/lib/utils";

type Item = { href: string; label: string; icon: LucideIcon; count?: (i: InboxT) => number; alert?: boolean };

/** Most used first: what needs a person, then asking, then browsing, agents, and the machinery. */
export const NAV: { group: string; items: Item[] }[] = [
  {
    group: "Work",
    items: [
      { href: "/", label: "Overview", icon: Activity },
      { href: "/review/", label: "Review", icon: Scale, count: (i) => i.review, alert: true },
      { href: "/inbox/", label: "Reports & gaps", icon: Inbox, count: (i) => i.reports.length + i.gaps.length, alert: true },
      { href: "/stale/", label: "Re-confirm", icon: Clock, count: (i) => i.stale },
      { href: "/ask/", label: "Ask", icon: MessageSquareText },
    ],
  },
  {
    group: "Knowledge",
    items: [
      { href: "/knowledge/", label: "Topics", icon: LibraryBig },
      { href: "/all/", label: "All units", icon: FileStack },
      { href: "/new/", label: "What's new", icon: Sparkles },
      { href: "/graph/", label: "Graph", icon: Network },
      { href: "/write/", label: "Write", icon: PenLine },
    ],
  },
  {
    group: "Agents",
    items: [
      { href: "/connect/", label: "Connect", icon: Plug },
      { href: "/agents/", label: "Agents", icon: Bot },
      { href: "/sessions/", label: "Sessions", icon: Workflow },
    ],
  },
  {
    group: "System",
    items: [
      { href: "/factory/", label: "Factory", icon: Factory },
    ],
  },
];

const norm = (p: string) => (p.endsWith("/") ? p : `${p}/`);
export function isActive(path: string, href: string) {
  if (href === "/") return path === "/";
  const h = norm(href), p = norm(path);
  return p === h || (h === "/knowledge/" && p === "/topic/") || (h === "/all/" && p === "/unit/");
}

function Brand({ org }: { org?: string }) {
  return (
    <Link href="/" className="group flex items-center gap-2.5 px-2">
      <span className="relative grid size-7 place-items-center overflow-hidden rounded-lg bg-foreground text-background">
        <svg viewBox="0 0 24 24" className="size-4" fill="none" stroke="currentColor" strokeWidth={2.2} strokeLinecap="round">
          <path d="M4 5h16M7 10h10M10 15h4M12 19.5v.01" />
        </svg>
        <span className="absolute inset-x-0 bottom-0 h-1 bg-lime transition-all group-hover:h-1.5" />
      </span>
      <span className="leading-none">
        <span className="block text-sm font-semibold tracking-tight">distill</span>
        {org && <span className="mt-0.5 block font-mono text-[10.5px] text-muted-foreground">{org}</span>}
      </span>
    </Link>
  );
}

function NavList({ inbox, onGo }: { inbox?: InboxT; onGo?: () => void }) {
  const path = usePathname();
  return (
    <nav className="space-y-4">
      {NAV.map((g) => (
        <div key={g.group}>
          <div className="mb-1 px-2.5 text-[11px] font-medium text-muted-foreground/70">{g.group}</div>
          <ul className="space-y-0.5">
            {g.items.map((it) => {
              const on = isActive(path, it.href);
              const n = inbox && it.count ? it.count(inbox) : 0;
              return (
                <li key={it.href}>
                  <Link href={it.href} onClick={onGo}
                    className={cn("relative flex items-center gap-2.5 rounded-md px-2.5 py-1.5 text-[13px] transition-colors",
                      on ? "font-medium text-foreground" : "text-muted-foreground hover:bg-muted hover:text-foreground")}>
                    {on && (
                      <motion.span layoutId="nav-on" transition={{ type: "spring", stiffness: 500, damping: 40 }}
                        className="absolute inset-0 rounded-md bg-muted ring-1 ring-border/60" />
                    )}
                    <it.icon className={cn("relative size-4", on && "text-primary")} />
                    <span className="relative flex-1">{it.label}</span>
                    {n > 0 && (
                      <span className={cn("relative rounded-full px-1.5 font-mono text-[10.5px] font-semibold tabular",
                        it.alert ? "bg-primary text-primary-foreground" : "bg-muted text-muted-foreground")}>{n}</span>
                    )}
                  </Link>
                </li>
              );
            })}
          </ul>
        </div>
      ))}
    </nav>
  );
}

function ThemeToggle() {
  const { resolvedTheme, setTheme } = useTheme();
  const ready = useSyncExternalStore(() => () => {}, () => true, () => false);
  const dark = ready && resolvedTheme === "dark";
  return (
    <Button variant="ghost" size="icon-sm" aria-label="Switch theme" onClick={() => setTheme(dark ? "light" : "dark")}>
      <AnimatePresence mode="wait" initial={false}>
        <motion.span key={dark ? "d" : "l"} initial={{ rotate: -90, opacity: 0 }} animate={{ rotate: 0, opacity: 1 }}
          exit={{ rotate: 90, opacity: 0 }} transition={{ duration: 0.2 }}>
          {dark ? <Moon className="size-4" /> : <Sun className="size-4" />}
        </motion.span>
      </AnimatePresence>
    </Button>
  );
}

function Who({ me }: { me?: Me }) {
  if (!me) return null;
  return (
    <div className="flex items-center gap-2.5 rounded-md px-1.5 py-1">
      <span className="grid size-7 place-items-center rounded-full bg-gradient-to-br from-primary to-teal text-[11px] font-semibold uppercase text-white">
        {me.name.replace(/^human:/, "").slice(0, 2)}
      </span>
      <div className="min-w-0 flex-1 leading-tight">
        <div className="truncate text-xs font-medium">{me.name.replace(/^human:/, "")}</div>
        <div className="font-mono text-[10px] text-muted-foreground">{me.reviewer ? "reviewer" : "reader"}</div>
      </div>
    </div>
  );
}

export function Shell({ children }: { children: ReactNode }) {
  const path = usePathname();
  const { data: me } = useApi<Me>("/api/me");
  const { data: inbox } = useApi<InboxT>("/api/inbox", { refreshInterval: 20000 });
  const [open, setOpen] = useState(false);
  const [palette, setPalette] = useState(false);
  const running = inbox?.auto?.running;

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const typing = e.target instanceof HTMLElement && e.target.closest("input, textarea, [contenteditable]");
      if ((e.key === "k" && (e.metaKey || e.ctrlKey)) || (e.key === "/" && !typing)) {
        e.preventDefault();
        setPalette((p) => !p);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  return (
    <div className="relative min-h-dvh">

      <aside className="fixed inset-y-0 left-0 z-30 hidden w-56 flex-col gap-4 border-r bg-sidebar px-2.5 py-4 lg:flex">
        <Brand org={me?.org} />
        <button onClick={() => setPalette(true)}
          className="flex items-center gap-2 rounded-md border bg-background px-2.5 py-1.5 text-left text-[13px] text-muted-foreground transition hover:border-primary/40 hover:text-foreground">
          <CommandIcon className="size-3.5" />
          <span className="flex-1">Search or jump…</span>
          <kbd className="rounded border bg-muted px-1 font-mono text-[10px]">⌘K</kbd>
        </button>
        <div className="-mx-1 flex-1 overflow-y-auto px-1"><NavList inbox={inbox} /></div>
        <div className="space-y-1 border-t pt-3">
          <div className="flex items-center justify-between px-1.5">
            <span className="inline-flex items-center gap-1.5 font-mono text-[10.5px] text-muted-foreground">
              <CircleDot className={cn("size-3", running ? "live-dot text-primary" : inbox?.auto?.enabled ? "text-lime" : "")} />
              {running ? `${running}…` : inbox?.auto?.enabled ? "curating on its own" : "manual"}
            </span>
            <ThemeToggle />
          </div>
          <Who me={me} />
        </div>
      </aside>

      {/* mobile top bar */}
      <header className="sticky top-0 z-30 flex items-center gap-2 border-b bg-sidebar px-3 py-2 lg:hidden">
        <Button variant="ghost" size="icon-sm" aria-label="Menu" onClick={() => setOpen(true)}><Menu className="size-4" /></Button>
        <Brand org={me?.org} />
        <div className="flex-1" />
        <Button variant="ghost" size="icon-sm" aria-label="Search" onClick={() => setPalette(true)}><Search className="size-4" /></Button>
        <ThemeToggle />
      </header>
      <Sheet open={open} onOpenChange={setOpen}>
        <SheetContent side="left" className="w-72 p-4">
          <SheetTitle className="sr-only">Navigation</SheetTitle>
          <div className="mb-6"><Brand org={me?.org} /></div>
          <NavList inbox={inbox} onGo={() => setOpen(false)} />
        </SheetContent>
      </Sheet>

      <main className="lg:pl-56">
        {/* Enter-only: the router has already swapped the children, so an exit would fade the new page. */}
        <motion.div key={path} initial={{ opacity: 0 }} animate={{ opacity: 1 }}
          transition={{ duration: 0.15, ease }} className="mx-auto w-full max-w-7xl px-4 pb-16 pt-5 md:px-8 md:pt-6">
          {children}
        </motion.div>
      </main>

      <Palette open={palette} onOpenChange={setPalette} reviewer={!!me?.reviewer} />
    </div>
  );
}
