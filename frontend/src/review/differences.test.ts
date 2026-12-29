import { expect, test } from "vitest";
import { differences } from "./differences";

const marked = (value: string, other: string) =>
  differences(value, other)
    .map((p) => (p.differs ? `[${p.text}]` : p.text))
    .join("");

test.each([
  ["1119985700", "1119985100", "1119985[7]00"],
  ["RAHIM", "RAHIM", "RAHIM"],
  ["12345", "1245", "12[3]45"],
  ["1245", "12345", "1245"], // the missing character shows in the other value
  ["AAB", "AAAB", "AAB"],
  ["ঢাকা", "ঢাকি", "ঢাক[া]"],
  ["", "7", ""],
])("%s against %s", (value, other, expected) => {
  expect(marked(value, other)).toBe(expected);
});
