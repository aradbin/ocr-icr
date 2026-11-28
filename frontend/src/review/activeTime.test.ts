import { expect, test } from "vitest";
import { ActiveTimer } from "./activeTime";

test("idle gaps over a minute are left out", () => {
  let now = 0;
  const timer = new ActiveTimer(() => now);
  now = 2_000;
  timer.touch(); // 2 s reading the crop
  now = 4_500;
  timer.touch(); // typing
  now = 4_500 + 90_000; // a 90 s break
  timer.touch();
  now += 1_000;
  expect(timer.elapsed()).toBe(5_500);
});

test("a gap of exactly a minute still counts", () => {
  let now = 0;
  const timer = new ActiveTimer(() => now);
  now = 60_000;
  expect(timer.elapsed()).toBe(60_000);
});
