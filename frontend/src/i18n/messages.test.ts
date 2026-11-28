import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import { IntlMessageFormat } from "intl-messageformat";
import { expect, test } from "vitest";
import { CATALOGS } from "./messages";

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
