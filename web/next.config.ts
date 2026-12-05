import { createHash } from "node:crypto";
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import type { NextConfig } from "next";

/**
 * One UI, three ways to run it (DISTILL_WEB):
 *  - "export"     (default for `next build`): static files that `distill serve` serves itself.
 *                 One process, no Node at runtime, works offline.
 *  - "standalone": its own Node server (e.g. a second container) that proxies the factory's
 *                 API, sign-in and MCP endpoints from DISTILL_URL.
 *  - dev          (`next dev`): hot reload, proxying to a running factory at DISTILL_URL.
 * The app only fetches from the browser, so every mode behaves the same.
 */
const mode =
  process.env.DISTILL_WEB ?? (process.env.NODE_ENV === "production" ? "export" : "dev");
const factory = (process.env.DISTILL_URL ?? "http://127.0.0.1:8780").replace(/\/$/, "");
const proxied = ["/api", "/auth", "/.well-known", "/mcp", "/docs", "/openapi.json"];

/** The build id is a hash of the sources, so rebuilding unchanged code gives byte-identical
 * files (the committed export only changes when the app does) and a changed app busts caches. */
function sourceHash(): string {
  const h = createHash("sha256");
  // CRLF and LF checkouts of the same commit must hash the same.
  const text = (f: string) => readFileSync(f, "utf8").replaceAll("\r\n", "\n");
  const walk = (dir: string) => {
    for (const name of readdirSync(dir).sort()) {
      const p = join(dir, name);
      if (statSync(p).isDirectory()) walk(p);
      else h.update(p.replaceAll("\\", "/")).update(text(p));
    }
  };
  walk("src");
  for (const f of ["package-lock.json", "next.config.ts"]) h.update(text(f));
  return h.digest("hex").slice(0, 16);
}

const nextConfig: NextConfig = {
  generateBuildId: async () => sourceHash(),
  ...(mode === "export"
    ? { output: "export", trailingSlash: true, images: { unoptimized: true } }
    : {}),
  ...(mode === "standalone" ? { output: "standalone" } : {}),
  ...(mode !== "export"
    ? {
        async rewrites() {
          return proxied.flatMap((p) => [
            { source: p, destination: `${factory}${p}` },
            { source: `${p}/:path*`, destination: `${factory}${p}/:path*` },
          ]);
        },
      }
    : {}),
  // A handful of static pages: two build workers are plenty, and keep the build from running
  // out of memory beside a local model on the same machine.
  experimental: { cpus: 2 },
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
};

export default nextConfig;
