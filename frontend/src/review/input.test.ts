import { describe, expect, test } from "vitest";
import { accept, complete, dateMask, type Rules } from "./input";

const rules = (over: Partial<Rules>): Rules => ({
  kind: "text",
  pattern: null,
  max_length: null,
  uppercase: false,
  options: [],
  ...over,
});

describe("accept", () => {
  const name = rules({ pattern: "^[A-Z .'\\-]*$", max_length: 10, uppercase: true });
  test("upper-cases names and refuses what the server would refuse", () => {
    expect(accept(name, "md. rahim")).toBe("MD. RAHIM");
    expect(accept(name, "RAHIM2")).toBeNull();
    expect(accept(name, "ABDUL KARIM")).toBeNull(); // 11 characters
  });
  test("digits only, Bengali digits only where the pattern allows them", () => {
    expect(accept(rules({ pattern: "^[0-9]*$" }), "১২৩")).toBeNull();
    expect(accept(rules({ pattern: "^[0-9০১২৩৪৫৬৭৮৯]*$" }), "১২৩")).toBe("১২৩");
  });
  test("the server's 'any' pattern refuses control characters", () => {
    expect(accept(rules({ pattern: "^[^\\x00-\\x1f\\x7f]*$" }), "a\u0007b")).toBeNull();
  });
});

test("dates are masked as dd/mm/yyyy", () => {
  expect(dateMask("0")).toBe("0");
  expect(dateMask("0503")).toBe("05/03");
  expect(dateMask("05031990")).toBe("05/03/1990");
  expect(dateMask("05/03/19901")).toBe("05/03/1990");
  expect(dateMask("ab")).toBe("");
});

test("complete values", () => {
  expect(complete(rules({ kind: "flag" }), false)).toBe(true);
  expect(complete(rules({ kind: "flag" }), null)).toBe(false);
  expect(complete(rules({ kind: "date" }), "05/03/19")).toBe(false);
  expect(complete(rules({ kind: "date" }), "05/03/1990")).toBe(true);
  const choice = rules({
    kind: "choice",
    options: [{ value: "male", label: "Male", label_bn: null }],
  });
  expect(complete(choice, "male")).toBe(true);
  expect(complete(choice, "other")).toBe(false);
  expect(complete(rules({}), "  ")).toBe(false);
});
