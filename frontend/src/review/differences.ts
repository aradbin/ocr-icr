/** A piece of a value, and whether the other person typed something else there. */
export interface Piece {
  text: string;
  differs: boolean;
}

/**
 * Where two typed values differ, to mark it for the person who settles them. Values of the same
 * length are compared character by character (most fields are one character per box); otherwise
 * everything between the common beginning and the common end is marked.
 */
export function differences(value: string, other: string): Piece[] {
  const a = [...value];
  const b = [...other];
  let marks: boolean[];
  if (a.length === b.length) {
    marks = a.map((c, i) => c !== b[i]);
  } else {
    const shorter = Math.min(a.length, b.length);
    let start = 0;
    while (start < shorter && a[start] === b[start]) {
      start += 1;
    }
    let end = 0;
    while (end < shorter - start && a[a.length - 1 - end] === b[b.length - 1 - end]) {
      end += 1;
    }
    marks = a.map((_, i) => i >= start && i < a.length - end);
  }
  const pieces: Piece[] = [];
  a.forEach((c, i) => {
    const differs = marks[i] === true;
    const last = pieces.at(-1);
    if (last?.differs === differs) {
      last.text += c;
    } else {
      pieces.push({ text: c, differs });
    }
  });
  return pieces;
}
