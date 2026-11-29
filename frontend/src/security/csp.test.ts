import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import { expect, test } from "vitest";
import { CONTENT_SECURITY_POLICY, CSP_DIRECTIVES } from "./csp";

const SRC = join(import.meta.dirname, "..");

function sources(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) return sources(path);
    return /\.tsx$/.test(name) && !/\.test\.tsx$/.test(name) ? [path] : [];
  });
}

test("the policy allows only our own origin and nothing inline", () => {
  expect(CSP_DIRECTIVES["script-src"]).toBe("'self'");
  expect(CSP_DIRECTIVES["style-src"]).toBe("'self'");
  expect(CSP_DIRECTIVES["frame-ancestors"]).toBe("'none'");
  expect(CONTENT_SECURITY_POLICY).not.toMatch(/unsafe-|\*|https?:|data:/);
});

test("no component uses inline styles or raw HTML (the CSP would block or allow too much)", () => {
  for (const path of sources(SRC)) {
    const text = readFileSync(path, "utf8");
    expect(text, path).not.toMatch(/\sstyle=\{/);
    expect(text, path).not.toMatch(/dangerouslySetInnerHTML/);
  }
});

test("nginx sends exactly this policy (deploy/web/security-headers.conf, ADR 0033)", () => {
  const conf = readFileSync(
    join(SRC, "..", "..", "deploy", "web", "security-headers.conf"),
    "utf8",
  );
  const sent = /add_header Content-Security-Policy "([^"]+)" always;/.exec(conf);
  expect(sent?.[1]).toBe(CONTENT_SECURITY_POLICY);
});
