// Checks the production build against the CSP (ADR 0031): no inline scripts, styles or event
// handlers, no data: or third-party URLs, and every referenced asset present in dist/.
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join, relative } from "node:path";

const dist = new URL("../dist/", import.meta.url).pathname;
const problems = [];

function files(dir) {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    return statSync(path).isDirectory() ? files(path) : [path];
  });
}

const all = files(dist);
const html = readFileSync(join(dist, "index.html"), "utf8");
for (const match of html.matchAll(/<script\b([^>]*)>([\s\S]*?)<\/script>/g)) {
  if (!/\bsrc=/.test(match[1]) || match[2].trim() !== "") problems.push("inline <script>");
}
if (/<style\b/i.test(html)) problems.push("inline <style>");
if (/\sstyle=/i.test(html)) problems.push("style attribute");
if (/\son[a-z]+=/i.test(html)) problems.push("inline event handler");
for (const match of html.matchAll(/\b(?:src|href)="([^"]+)"/g)) {
  const url = match[1];
  if (!url.startsWith("/")) problems.push(`not same-origin: ${url}`);
  else if (!all.includes(join(dist, url))) problems.push(`missing asset: ${url}`);
}
for (const path of all.filter((p) => /\.(css|js)$/.test(p))) {
  const text = readFileSync(path, "utf8");
  // Absolute URLs elsewhere in JS (e.g. links in React's error messages) are never loaded:
  // connect-src, img-src and the other directives allow 'self' only.
  if (/url\(\s*["']?(?:data:|https?:|\/\/)/i.test(text)) {
    problems.push(`external or data URL in ${relative(dist, path)}`);
  }
}

if (problems.length > 0) {
  console.error(`dist/ breaks the Content Security Policy:\n- ${problems.join("\n- ")}`);
  process.exit(1);
}
console.log(`dist/ fits the Content Security Policy (${all.length} files checked).`);
