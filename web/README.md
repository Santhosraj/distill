# distill web app

The screens people use to oversee the knowledge factory: the review queue, reports and
gaps, knowledge and its trace, the knowledge graph, agents and sessions, and connecting a
new agent. Agents do not need it; they use MCP or the CLI.

Next.js (App Router), Tailwind, shadcn/ui (Base UI) and Motion. Every page is client-side
and reads `/api` as the signed-in person, so the same build runs three ways.

## Run it

| How | Command | What you get |
|---|---|---|
| **Served by distill** (default) | `npm run export` | Builds static files and copies them to `src/distill/serve/web`. `distill serve` then serves them at `/`: one process, no Node at runtime. |
| **Its own server** | `DISTILL_WEB=standalone DISTILL_URL=https://factory.example.com npm run build` | A Node server (`.next/standalone`) that proxies `/api`, `/auth`, `/mcp` and `/.well-known` to the factory. |
| **Develop** | `DISTILL_URL=http://127.0.0.1:8780 npm run dev` | Hot reload against a running factory. |

`DISTILL_URL` defaults to `http://127.0.0.1:8780`.

The built files are committed under `src/distill/serve/web`, so `pip install` from GitHub
gets the web app without Node. Run `npm run export` after changing anything here, and commit
the result with the change. If that folder is missing, distill falls back to its
single-file page. That page is always available at `/classic`.

## Layout

- `src/app/*/page.tsx`: one folder per screen. Pages that need an id read it from the query
  string (`/unit/?id=…`, `/topic/?t=…`, `/review/?c=…`), so the static export needs no
  per-id pages.
- `src/lib/api.ts`: the API client. It sends the sign-in cookie and the `X-Distill` header
  the factory requires on writes. On a 401 it goes to sign-in, or asks for a key when
  sign-in is off. It also holds the response types.
- `src/components/shell.tsx`: navigation, the ⌘K palette and the theme toggle.
  `bits.tsx` holds the small shared pieces (motion, pills, diff, prose).
- `scripts/export.mjs` copies the build into the Python package. It also adds the flat file
  names the router uses for prefetches, so any static host serves them.
