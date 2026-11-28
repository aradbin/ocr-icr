import { describe, expect, test } from "vitest";
import { project, regionPoints } from "./homography";

describe("homography", () => {
  test("scales millimetres to pixels and shifts", () => {
    const h = [10, 0, 5, 0, 10, 7, 0, 0, 1]; // 10 px per mm, offset (5, 7)
    expect(project(h, 2, 3)).toEqual([25, 37]);
    expect(regionPoints(h, [1, 1, 2, 1])).toBe("15.0,17.0 35.0,17.0 35.0,27.0 15.0,27.0");
  });

  test("divides by the projective term", () => {
    const h = [1, 0, 0, 0, 1, 0, 0, 0, 2];
    expect(project(h, 4, 6)).toEqual([2, 3]);
  });

  test("refuses anything but a 3×3 matrix", () => {
    expect(() => project([1, 0, 0], 0, 0)).toThrow(RangeError);
  });
});
