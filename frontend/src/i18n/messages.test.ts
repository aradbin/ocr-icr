import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import { IntlMessageFormat } from "intl-messageformat";
import { expect, test } from "vitest";
import { CATALOGS, type MessageId } from "./messages";

const SRC = join(import.meta.dirname, "..");

function sources(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) return sources(path);
    return /\.tsx?$/.test(name) && !/\.test\.tsx?$/.test(name) ? [path] : [];
  });
}

test("every message is valid ICU MessageFormat in every catalogue", () => {
  for (const [locale, catalog] of Object.entries(CATALOGS)) {
    for (const [id, message] of Object.entries(catalog)) {
      expect(() => new IntlMessageFormat(message, locale), `${locale} ${id}`).not.toThrow();
    }
  }
});

test("every catalogue has the same IDs as English", () => {
  const ids = Object.keys(CATALOGS.en).sort();
  for (const catalog of Object.values(CATALOGS)) {
    expect(Object.keys(catalog).sort()).toEqual(ids);
  }
});

interface Node {
  type: number;
  value?: string;
  options?: Record<string, { value: Node[] }>;
}
const SELECT = 5; // element types of @formatjs/icu-messageformat-parser
const PLURAL = 6;
const POUND = 7;

/** The arguments a message shows (not only branches on), and the options of each select. */
function used(nodes: Node[], plural = ""): { shown: Set<string>; selects: Set<string> } {
  const shown = new Set<string>();
  const selects = new Set<string>();
  for (const node of nodes) {
    const name = node.value ?? "";
    if (node.type === POUND) {
      shown.add(plural);
    } else if (node.options) {
      if (node.type === SELECT) {
        selects.add(`${name}: ${Object.keys(node.options).sort().join(" ")}`);
      }
      for (const option of Object.values(node.options)) {
        const inner = used(option.value, node.type === PLURAL ? name : plural);
        for (const s of inner.shown) shown.add(s);
        for (const s of inner.selects) selects.add(s);
      }
    } else if (node.type !== 0) {
      shown.add(name);
    }
  }
  return { shown, selects };
}

test("translations show the same values and cover the same cases as English", () => {
  const parse = (message: string) => used(new IntlMessageFormat(message, "en").getAst() as Node[]);
  for (const [id, message] of Object.entries(CATALOGS.en)) {
    expect(parse(CATALOGS.bn[id as MessageId]), id).toEqual(parse(message));
  }
});

test("every Bangla message is in Bangla", () => {
  const wordless = new Set([
    "language.en", // each language is named in itself
    "code.unknown",
    "delivery.reason.other",
    "deliveries.http",
    "sessions.when",
    "supervision.when",
  ]);
  const missed = Object.entries(CATALOGS.bn)
    .filter(([id, message]) => !wordless.has(id) && !/[\u0980-\u09ff]/.test(message))
    .map(([id]) => id);
  expect(missed).toEqual([]);
});

test("every message is used somewhere (no dead strings to translate)", () => {
  const code = sources(SRC)
    .map((p) => readFileSync(p, "utf8"))
    .join("\n");
  const unused = Object.keys(CATALOGS.en).filter((id) => {
    const prefix = id.slice(0, id.lastIndexOf(".") + 1);
    return !code.includes(`"${id}"`) && !code.includes(`\`${prefix}\${`);
  });
  expect(unused).toEqual([]);
});
