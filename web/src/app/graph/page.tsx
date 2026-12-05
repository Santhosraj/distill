"use client";

import { Maximize2, Search } from "lucide-react";
import dynamic from "next/dynamic";
import { useRouter } from "next/navigation";
import { useTheme } from "next-themes";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Empty, Kind, Loading, PageHead } from "@/components/bits";
import { Button } from "@/components/ui/button";
import { type GraphData, useApi } from "@/lib/api";
import { cn } from "@/lib/utils";

// The canvas graph touches `window`, so it only ever loads in the browser.
const ForceGraph = dynamic(() => import("react-force-graph-2d"), { ssr: false, loading: () => <Loading lines={4} /> });

type N = GraphData["nodes"][number] & { x?: number; y?: number };
type L = { source: string | N; target: string | N; kind: string };
const TYPES = ["unit", "topic", "source", "person"] as const;
const TYPE_LABEL = { unit: "Knowledge", topic: "Topics", source: "Sources", person: "People" };

/** Pulls every node gently toward the centre, so separate clusters stay in view. */
function gravity(strength = 0.06) {
  let nodes: { x?: number; y?: number; vx?: number; vy?: number }[] = [];
  const force = (alpha: number) => {
    for (const n of nodes) {
      n.vx = (n.vx ?? 0) - (n.x ?? 0) * strength * alpha;
      n.vy = (n.vy ?? 0) - (n.y ?? 0) * strength * alpha;
    }
  };
  force.initialize = (ns: typeof nodes) => { nodes = ns; };
  return force;
}

function cssVar(name: string) {
  if (typeof window === "undefined") return "#888";
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim() || "#888";
}

export default function Graph() {
  const router = useRouter();
  const { resolvedTheme } = useTheme();
  const { data, error } = useApi<GraphData>("/api/graph");
  const box = useRef<HTMLDivElement>(null);
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const fg = useRef<any>(undefined);
  const [size, setSize] = useState({ w: 800, h: 600 });
  const [on, setOn] = useState<Record<string, boolean>>({ unit: true, topic: true, source: true, person: true });
  const [hover, setHover] = useState<N | null>(null);
  const [q, setQ] = useState("");

  useEffect(() => {
    const el = box.current;
    if (!el) return;
    const ro = new ResizeObserver(([e]) => setSize({ w: e.contentRect.width, h: e.contentRect.height }));
    ro.observe(el);
    return () => ro.disconnect();
  }, [data]);

  // Colours come from the theme tokens, re-read when the theme flips.
  const palette = useMemo(() => {
    void resolvedTheme;
    return {
      topic: cssVar("--primary"), source: cssVar("--teal"), person: cssVar("--amber"),
      fg: cssVar("--foreground"), muted: cssVar("--muted-foreground"), border: cssVar("--border"), bg: cssVar("--background"),
      kind: (k?: string) => cssVar(`--k-${k ?? "fact"}`),
      // Canvas fonts can't read CSS variables; resolve the real family once.
      font: typeof window === "undefined" ? "system-ui" : getComputedStyle(document.body).fontFamily,
    };
  }, [resolvedTheme]);

  const graph = useMemo(() => {
    if (!data) return { nodes: [] as N[], links: [] as L[] };
    const nodes = data.nodes.filter((n) => on[n.type]).map((n) => ({ ...n }));
    const ids = new Set(nodes.map((n) => n.id));
    const links = data.edges.filter((e) => ids.has(e.source) && ids.has(e.target)).map((e) => ({ ...e }));
    return { nodes, links };
  }, [data, on]);

  const neighbours = useMemo(() => {
    const m = new Map<string, Set<string>>();
    for (const l of data?.edges ?? []) {
      (m.get(l.source) ?? m.set(l.source, new Set()).get(l.source)!).add(l.target);
      (m.get(l.target) ?? m.set(l.target, new Set()).get(l.target)!).add(l.source);
    }
    return m;
  }, [data]);

  // Tune the forces once the canvas has mounted (it loads lazily, so wait for its ref).
  const tuned = useRef(false);
  useEffect(() => {
    if (tuned.current || !graph.nodes.length) return;
    let frame = 0;
    const tune = () => {
      const g = fg.current;
      if (!g) { frame = requestAnimationFrame(tune); return; }
      tuned.current = true;
      g.d3Force("gravity", gravity());
      g.d3Force("charge")?.strength(-45);
      g.d3Force("link")?.distance(28);
      g.d3ReheatSimulation();
    };
    frame = requestAnimationFrame(tune);
    return () => cancelAnimationFrame(frame);
  }, [graph]);

  const focus = useCallback((n: N) => {
    if (n.x == null || n.y == null) return;
    fg.current?.centerAt(n.x, n.y, 600);
    fg.current?.zoom(3, 600);
  }, []);
  const find = (text: string) => {
    setQ(text);
    const term = text.trim().toLowerCase();
    if (term.length < 2) return;
    const n = graph.nodes.find((x) => x.label.toLowerCase().includes(term));
    if (n) { setHover(n); focus(n); }
  };

  const lit = (id: string) => !hover || hover.id === id || neighbours.get(hover.id)?.has(id);
  const idOf = (x: string | N) => (typeof x === "string" ? x : x.id);

  const radius = (n: N) => n.type === "topic" ? 4 + Math.sqrt(n.weight ?? 1) * 1.6 : n.type === "unit" ? 3 + Math.min(4, Math.sqrt(n.uses ?? 0)) : 2.5;

  return (
    <>
      <PageHead eyebrow="Knowledge" title={<>The <span className="text-gradient">graph</span></>}
        lede="Units, the topics they belong to, the sources they cite and the people behind them. Hover to see what connects; click knowledge to open it." />
      {error ? <Empty>{String(error.message)}</Empty> : !data ? <Loading lines={6} /> : (
        <div className="relative overflow-hidden rounded-3xl border bg-card">
          <div className="absolute inset-x-0 top-0 z-10 flex flex-wrap items-center gap-2 p-3">
            <div className="flex items-center gap-1.5 rounded-full border bg-background/80 px-3 backdrop-blur">
              <Search className="size-3.5 text-muted-foreground" />
              <input value={q} onChange={(e) => find(e.target.value)} placeholder="Find a node" className="h-8 w-40 bg-transparent text-sm outline-none" />
            </div>
            {TYPES.map((t) => (
              <button key={t} onClick={() => setOn((o) => ({ ...o, [t]: !o[t] }))}
                className={cn("inline-flex items-center gap-1.5 rounded-full border bg-background/80 px-3 py-1.5 text-xs backdrop-blur transition", !on[t] && "opacity-40")}>
                <span className="size-2 rounded-full" style={{ background: t === "unit" ? palette.kind("fact") : palette[t] }} />
                {TYPE_LABEL[t]} <span className="font-mono text-muted-foreground">{data.counts[t] ?? data.nodes.filter((n) => n.type === t).length}</span>
              </button>
            ))}
            <Button variant="outline" size="icon-sm" className="ml-auto bg-background/80" aria-label="Fit" onClick={() => fg.current?.zoomToFit(500, 40)}><Maximize2 /></Button>
          </div>

          <div ref={box} className="bg-dots h-[70vh] min-h-[480px] w-full">
            {graph.nodes.length === 0 ? <div className="grid h-full place-items-center text-sm text-muted-foreground">Nothing to draw yet.</div> : (
              <ForceGraph
                ref={fg}
                width={size.w} height={size.h}
                graphData={graph}
                backgroundColor="rgba(0,0,0,0)"
                cooldownTicks={120} warmupTicks={60}
                d3VelocityDecay={0.3}
                onEngineStop={() => { if (!hover) fg.current?.zoomToFit(400, 50); }}
                nodeRelSize={1}
                minZoom={0.5} maxZoom={4}
                nodeVal={(n: object) => radius(n as N) ** 2}
                nodeLabel={() => ""}
                linkColor={(l: object) => {
                  const x = l as L;
                  return hover && (idOf(x.source) === hover.id || idOf(x.target) === hover.id) ? palette.topic : palette.border;
                }}
                linkWidth={(l: object) => { const x = l as L; return hover && (idOf(x.source) === hover.id || idOf(x.target) === hover.id) ? 1.6 : 0.6; }}
                linkDirectionalParticles={(l: object) => { const x = l as L; return hover && (idOf(x.source) === hover.id || idOf(x.target) === hover.id) ? 2 : 0; }}
                linkDirectionalParticleWidth={2}
                onNodeHover={(n: object | null) => setHover(n as N | null)}
                onNodeClick={(n: object) => {
                  const x = n as N;
                  if (x.type === "unit") router.push(`/unit/?id=${x.id.replace(/^unit:/, "")}`);
                  else if (x.type === "topic") router.push(`/topic/?t=${encodeURIComponent(x.label)}`);
                  else focus(x);
                }}
                nodeCanvasObject={(n: object, ctx: CanvasRenderingContext2D, scale: number) => {
                  const x = n as N;
                  if (x.x == null || x.y == null) return;
                  const r = radius(x);
                  const color = x.type === "unit" ? palette.kind(x.kind) : palette[x.type];
                  ctx.globalAlpha = lit(x.id) ? 1 : 0.12;
                  ctx.beginPath();
                  if (x.type === "source") ctx.rect(x.x - r, x.y - r, r * 2, r * 2);
                  else ctx.arc(x.x, x.y, r, 0, 2 * Math.PI);
                  ctx.fillStyle = color;
                  ctx.fill();
                  if (x.stale) { ctx.lineWidth = 1.2 / scale * 2; ctx.strokeStyle = palette.person; ctx.stroke(); }
                  // Topics always; the rest on hover (with their neighbours), or units when zoomed well in.
                  const showLabel = x.type === "topic" || hover?.id === x.id || (hover && lit(x.id)) || (x.type === "unit" && scale > 3.5);
                  if (showLabel) {
                    const fs = (x.type === "topic" ? 12 : 11) / scale; // constant size on screen
                    ctx.font = `${x.type === "topic" ? 600 : 400} ${fs}px ${palette.font}`;
                    ctx.textAlign = "center"; ctx.textBaseline = "top";
                    const label = x.label.length > 42 ? `${x.label.slice(0, 40)}…` : x.label;
                    ctx.lineWidth = 3 / scale; ctx.strokeStyle = palette.bg; ctx.strokeText(label, x.x, x.y + r + 1.5);
                    ctx.fillStyle = x.type === "topic" ? palette.fg : palette.muted;
                    ctx.fillText(label, x.x, x.y + r + 1.5);
                  }
                  ctx.globalAlpha = 1;
                }}
                nodePointerAreaPaint={(n: object, color: string, ctx: CanvasRenderingContext2D) => {
                  const x = n as N;
                  if (x.x == null || x.y == null) return;
                  ctx.fillStyle = color; ctx.beginPath(); ctx.arc(x.x, x.y, radius(x) + 2, 0, 2 * Math.PI); ctx.fill();
                }}
              />
            )}
          </div>

          {hover && (
            <div className="pointer-events-none absolute bottom-3 left-3 max-w-sm rounded-2xl border bg-background/90 p-4 shadow-xl backdrop-blur">
              <div className="mb-1 flex items-center gap-2">
                {hover.type === "unit" ? <Kind kind={hover.kind ?? "fact"} /> : <span className="font-mono text-[10.5px] uppercase tracking-wider text-muted-foreground">{hover.type}</span>}
                {hover.stale && <span className="font-mono text-[10.5px] text-amber">re-confirm</span>}
              </div>
              <div className="text-sm font-medium">{hover.label}</div>
              <div className="mt-1 font-mono text-[10.5px] text-muted-foreground">
                {neighbours.get(hover.id)?.size ?? 0} connection{neighbours.get(hover.id)?.size === 1 ? "" : "s"}
                {hover.uses ? ` · used ${hover.uses}×` : ""}{hover.connector ? ` · ${hover.connector}` : ""}
              </div>
            </div>
          )}
        </div>
      )}
    </>
  );
}
