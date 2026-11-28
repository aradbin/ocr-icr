/** A point in template millimetres projected onto the page image (pixels) by a row-major 3×3
 * homography (ADR 0006: template mm → scan px). */
export function project(h: readonly number[], x: number, y: number): [number, number] {
  if (h.length !== 9) {
    throw new RangeError("homography_size");
  }
  const [a = 0, b = 0, c = 0, d = 0, e = 0, f = 0, g = 0, i = 0, j = 1] = h;
  const w = g * x + i * y + j;
  return [(a * x + b * y + c) / w, (d * x + e * y + f) / w];
}

/** A field region (x, y, width, height in mm) as a polygon on the page, for an SVG `points`. */
export function regionPoints(h: readonly number[], region: readonly number[]): string {
  const [x = 0, y = 0, width = 0, height = 0] = region;
  const corners: [number, number][] = [
    [x, y],
    [x + width, y],
    [x + width, y + height],
    [x, y + height],
  ];
  return corners
    .map(([cx, cy]) => project(h, cx, cy))
    .map(([u, v]) => `${u.toFixed(1)},${v.toFixed(1)}`)
    .join(" ");
}
