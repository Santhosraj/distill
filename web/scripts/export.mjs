// Copy the static build (out/) into the Python package, where `distill serve` serves it.
import { copyFileSync, cpSync, existsSync, readdirSync, rmSync, statSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const out = join(here, "..", "out");
const dest = join(here, "..", "..", "src", "distill", "serve", "web");

if (!existsSync(join(out, "index.html"))) {
  console.error("No build in web/out. Run `npm run build` first.");
  process.exit(1);
}
// The router prefetches `<route>/__next.<seg>.__PAGE__.txt`, but the export writes it as
// `<route>/__next.<seg>/__PAGE__.txt`. Add the flat name beside it so any static host
// (distill's own included) answers the prefetch instead of a 404.
function flatten(dir) {
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    if (!statSync(p).isDirectory()) continue;
    if (name.startsWith("__next.")) {
      const walk = (d, prefix) => {
        for (const f of readdirSync(d)) {
          const q = join(d, f);
          if (statSync(q).isDirectory()) walk(q, `${prefix}.${f}`);
          else copyFileSync(q, join(dir, `${prefix}.${f}`));
        }
      };
      walk(p, name);
    } else if (name !== "_next") flatten(p);
  }
}
flatten(out);
rmSync(dest, { recursive: true, force: true });
cpSync(out, dest, { recursive: true });
console.log(`Copied the web app to ${dest}`);
