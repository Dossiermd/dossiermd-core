// Where a relation's line runs between two boxes. Pure, so the rules can be tested without a
// browser (geometry.test.ts).

export interface Box {
  left: number;
  top: number;
  width: number;
  height: number;
}

export interface Route {
  /** An SVG path. */
  d: string;
  /** Where the relation's label sits when read from `a`: just outside `b`. */
  label: { x: number; y: number };
  /** The same when read from `b`: just outside `a`. */
  labelStart: { x: number; y: number };
}

/** Space left between a box and the end of a line that meets it. */
const GAP = 3;
/** Two boxes on one row closer than this are joined by a straight line. */
const NEIGHBOUR = 72;

/** How far outside a box a label sits. */
const LABEL_OFFSET = 12;

const clamp = (value: number, limit: number) => Math.max(-limit, Math.min(limit, value));

function cubic(p: number[][], t: number) {
  const u = 1 - t;
  const at = (i: number) =>
    u * u * u * p[0][i] + 3 * u * u * t * p[1][i] + 3 * u * t * t * p[2][i] + t * t * t * p[3][i];
  return { x: at(0), y: at(1) };
}

const round = (n: number) => Math.round(n * 10) / 10;

/**
 * A line from box `a` to box `b`.
 *
 * - `b` below `a`: out of the bottom of `a`, into the top of `b`, as an S-curve.
 * - `b` above `a`: the mirror of that.
 * - On one row and next to each other: straight across the gap.
 * - On one row with something between: an arc over the row, so the line is not hidden.
 *
 * Each end leans a little towards the other box, so several lines into one box fan out.
 */
export function route(a: Box, b: Box): Route {
  const acx = a.left + a.width / 2;
  const bcx = b.left + b.width / 2;
  const lean = (from: Box, towards: number, own: number) => own + clamp((towards - own) * 0.25, from.width * 0.36);
  let p: number[][];
  // Which way each end leaves its box: 1 down, -1 up, 0 sideways.
  let [out1, out2] = [0, 0];

  if (b.top >= a.top + a.height) {
    const y1 = a.top + a.height + GAP;
    const y2 = b.top - GAP;
    const mid = (y1 + y2) / 2;
    const [x1, x2] = [lean(a, bcx, acx), lean(b, acx, bcx)];
    p = [[x1, y1], [x1, mid], [x2, mid], [x2, y2]];
    [out1, out2] = [1, -1];
  } else if (a.top >= b.top + b.height) {
    const y1 = a.top - GAP;
    const y2 = b.top + b.height + GAP;
    const mid = (y1 + y2) / 2;
    const [x1, x2] = [lean(a, bcx, acx), lean(b, acx, bcx)];
    p = [[x1, y1], [x1, mid], [x2, mid], [x2, y2]];
    [out1, out2] = [-1, 1];
  } else {
    const leftToRight = bcx >= acx;
    const gap = leftToRight ? b.left - (a.left + a.width) : a.left - (b.left + b.width);
    if (gap <= NEIGHBOUR) {
      const x1 = leftToRight ? a.left + a.width + GAP : a.left - GAP;
      const x2 = leftToRight ? b.left - GAP : b.left + b.width + GAP;
      const y = (Math.max(a.top, b.top) + Math.min(a.top + a.height, b.top + b.height)) / 2;
      p = [[x1, y], [x1, y], [x2, y], [x2, y]];
    } else {
      const [x1, x2] = [lean(a, bcx, acx), lean(b, acx, bcx)];
      const [y1, y2] = [a.top - GAP, b.top - GAP];
      const over = Math.min(y1, y2) - Math.min(44, 14 + Math.abs(x2 - x1) * 0.06);
      p = [[x1, y1], [x1, over], [x2, over], [x2, y2]];
      [out1, out2] = [-1, -1];
    }
  }

  const [s, c1, c2, e] = p.map(([x, y]) => [round(x), round(y)]);
  // Just outside the box at each end, in the space between rows; a straight line has one middle.
  const middle = cubic(p, 0.5);
  const near = out1 ? { x: p[0][0], y: p[0][1] + out1 * LABEL_OFFSET } : middle;
  const far = out2 ? { x: p[3][0], y: p[3][1] + out2 * LABEL_OFFSET } : middle;
  return {
    d: `M${s[0]} ${s[1]}C${c1[0]} ${c1[1]} ${c2[0]} ${c2[1]} ${e[0]} ${e[1]}`,
    label: { x: round(far.x), y: round(far.y) },
    labelStart: { x: round(near.x), y: round(near.y) },
  };
}
