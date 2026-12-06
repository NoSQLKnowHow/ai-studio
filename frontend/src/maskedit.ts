// The mask editor's rules (DESIGN.md §48.5): what a person marks on a picture, kept as a list of simple operations so that it can be undone, redone, drawn on screen at any size and
// sent to the server as a black and white picture. Everything here is pure (no canvas, no DOM), so every rule is tested on exact pixels.
//
// Coordinates are NORMALISED to the picture: x and y from 0 to 1 across its width and height, so the same operations draw the same region at the size shown on screen (a screen
// picture is smaller than the real one) and at the size sent. A brush's radius is a fraction of the picture's LONG side, so that a brush stroke is round whatever the picture's shape.

export type MaskOp =
  | { kind: "brush"; erase: boolean; radius: number; points: Array<[number, number]> } // a stroke: a round brush dragged along the points (one point is a dab)
  | { kind: "ellipse"; erase: boolean; cx: number; cy: number; rx: number; ry: number } // a circle or an oval: centre and the two radii, as fractions of the width and the height
  | { kind: "rect"; erase: boolean; x0: number; y0: number; x1: number; y1: number } // a rectangle from corner to corner (x0 <= x1, y0 <= y1)
  | { kind: "all"; erase: boolean }; // the whole picture, marked or cleared

/** What the person is using. "circle" is drawn from its centre out (how a thing is circled); "rect" from corner to corner; "brush" along the pointer. */
export type Tool = "brush" | "circle" | "rect";

export const BRUSH_MIN = 0.004; // a brush's radius as a fraction of the long side: a few pixels of a 1,000 pixel picture, to
export const BRUSH_MAX = 0.15; // …about a seventh of the picture
export const BRUSH_DEFAULT = 0.03;
export const WORK_LONG_SIDE = 1024; // the mask is made and sent at no more than this on its long side: the server scales it up to the picture and the edge is soft anyway
export const MASTER_WORK_LONG_SIDE = 2048; // …and for a big TIFF master twice that: the picture is a hundred megapixels, so a mask pixel is several of its own and a finer mask places the line better (DESIGN.md §49.5)
export const EDGE_CAP = 1024; // the most an edge may be on any picture: the server's own cap (`localedit.EDGE_CAP`)

const clamp = (value: number, low: number, high: number) => Math.min(high, Math.max(low, value));
const unit = (value: number) => clamp(value, 0, 1);

/** The size the mask is made at for a picture of this size: the same shape, at most WORK_LONG_SIDE on the long side, and never below one pixel. */
export function workSize(width: number, height: number, longSide = WORK_LONG_SIDE): { width: number; height: number } {
  const scale = Math.min(1, longSide / Math.max(width, height, 1));
  return { width: Math.max(1, Math.round(width * scale)), height: Math.max(1, Math.round(height * scale)) };
}

// ---------------------------------------------------------------- making an operation from what the pointer did
/** A brush stroke that has begun at `point`. */
export function startStroke(point: readonly [number, number], radius: number, erase: boolean): MaskOp {
  return { kind: "brush", erase, radius: clamp(radius, BRUSH_MIN, BRUSH_MAX), points: [[unit(point[0]), unit(point[1])]] };
}

/** The stroke with one more point, unless the pointer has hardly moved: a point closer than a quarter of the brush to the last adds nothing but weight. `width` and `height` are the picture's, in pixels. */
export function extendStroke(op: MaskOp, point: readonly [number, number], width: number, height: number): MaskOp {
  if (op.kind !== "brush") return op;
  const last = op.points[op.points.length - 1];
  const next: [number, number] = [unit(point[0]), unit(point[1])];
  const moved = Math.hypot((next[0] - last[0]) * width, (next[1] - last[1]) * height);
  return moved < (op.radius * Math.max(width, height)) / 4 ? op : { ...op, points: [...op.points, next] };
}

/** A circle drawn from its centre `from` out to the edge `to`: round on the picture, whatever its shape (so the two radii differ as a fraction of the width and of the height). */
export function circleOp(from: readonly [number, number], to: readonly [number, number], width: number, height: number, erase: boolean): MaskOp {
  const radius = Math.hypot((to[0] - from[0]) * width, (to[1] - from[1]) * height);
  return { kind: "ellipse", erase, cx: unit(from[0]), cy: unit(from[1]), rx: radius / width, ry: radius / height };
}

/** A rectangle from one corner to the other, in either order. */
export function rectOp(a: readonly [number, number], b: readonly [number, number], erase: boolean): MaskOp {
  return { kind: "rect", erase, x0: unit(Math.min(a[0], b[0])), y0: unit(Math.min(a[1], b[1])), x1: unit(Math.max(a[0], b[0])), y1: unit(Math.max(a[1], b[1])) };
}

/** A rectangle from four percentages (left, top, right, bottom) typed in, the way for a person who cannot use a pointer; null when they do not make a rectangle (not numbers, outside 0 to
 *  100, or no width or height). */
export function rectFromPercent(left: number, top: number, right: number, bottom: number, erase = false): MaskOp | null {
  const values = [left, top, right, bottom];
  if (values.some((value) => !Number.isFinite(value) || value < 0 || value > 100)) return null;
  if (right <= left || bottom <= top) return null;
  return rectOp([left / 100, top / 100], [right / 100, bottom / 100], erase);
}

/** Whether an operation changes anything: a rectangle or an oval with no size marks nothing, and is not worth an undo step. */
export function isMeaningful(op: MaskOp, width: number, height: number): boolean {
  switch (op.kind) {
    case "brush": return op.points.length > 0;
    case "ellipse": return op.rx * width >= 0.5 && op.ry * height >= 0.5;
    case "rect": return (op.x1 - op.x0) * width >= 1 && (op.y1 - op.y0) * height >= 1;
    case "all": return true;
  }
}

// ---------------------------------------------------------------- history: undo and redo
export interface History {
  ops: MaskOp[]; // what has been done, oldest first
  undone: MaskOp[]; // what was undone, the most recently undone last (so Redo takes the last)
}

export const emptyHistory: History = { ops: [], undone: [] };
export const addOp = (history: History, op: MaskOp): History => ({ ops: [...history.ops, op], undone: [] }); // a new mark ends what could have been redone
export const undo = (history: History): History => (history.ops.length ? { ops: history.ops.slice(0, -1), undone: [...history.undone, history.ops[history.ops.length - 1]] } : history);
export const redo = (history: History): History => (history.undone.length ? { ops: [...history.ops, history.undone[history.undone.length - 1]], undone: history.undone.slice(0, -1) } : history);
export const canUndo = (history: History) => history.ops.length > 0;
export const canRedo = (history: History) => history.undone.length > 0;
/** Clear is an operation like any other (so that it can be undone): it erases everything. */
export const clearAll = (history: History): History => addOp(history, { kind: "all", erase: true });

// ---------------------------------------------------------------- drawing the region into pixels
/** Draw one operation into `out` (a region of `width` by `height` pixels, 255 marked and 0 not), changing it in place. A pixel belongs to a shape when its centre does. */
export function applyOp(out: Uint8Array, op: MaskOp, width: number, height: number): void {
  const long = Math.max(width, height);
  const value = op.erase ? 0 : 255;
  if (op.kind === "all") {
    out.fill(value);
  } else if (op.kind === "rect") {
    const left = Math.max(0, Math.ceil(op.x0 * width - 0.5)); // the first pixel whose centre is inside
    const right = Math.min(width - 1, Math.ceil(op.x1 * width - 0.5) - 1);
    const top = Math.max(0, Math.ceil(op.y0 * height - 0.5));
    const bottom = Math.min(height - 1, Math.ceil(op.y1 * height - 0.5) - 1);
    for (let y = top; y <= bottom; y++) out.fill(value, y * width + left, y * width + right + 1);
  } else if (op.kind === "ellipse") {
    const cx = op.cx * width;
    const cy = op.cy * height;
    const rx = op.rx * width;
    const ry = op.ry * height;
    if (rx <= 0 || ry <= 0) return;
    for (let y = Math.max(0, Math.floor(cy - ry)); y <= Math.min(height - 1, Math.ceil(cy + ry)); y++) {
      for (let x = Math.max(0, Math.floor(cx - rx)); x <= Math.min(width - 1, Math.ceil(cx + rx)); x++) {
        const dx = (x + 0.5 - cx) / rx;
        const dy = (y + 0.5 - cy) / ry;
        if (dx * dx + dy * dy <= 1) out[y * width + x] = value;
      }
    }
  } else {
    const radius = op.radius * long;
    const points = op.points.map(([px, py]): [number, number] => [px * width, py * height]);
    for (let i = 0; i < points.length; i++) {
      const a = points[i];
      const b = points[i + 1] ?? a; // the last point alone is a dab
      const x0 = Math.max(0, Math.floor(Math.min(a[0], b[0]) - radius));
      const x1 = Math.min(width - 1, Math.ceil(Math.max(a[0], b[0]) + radius));
      const y0 = Math.max(0, Math.floor(Math.min(a[1], b[1]) - radius));
      const y1 = Math.min(height - 1, Math.ceil(Math.max(a[1], b[1]) + radius));
      const dx = b[0] - a[0];
      const dy = b[1] - a[1];
      const length2 = dx * dx + dy * dy;
      for (let y = y0; y <= y1; y++) {
        for (let x = x0; x <= x1; x++) {
          const t = length2 === 0 ? 0 : clamp(((x + 0.5 - a[0]) * dx + (y + 0.5 - a[1]) * dy) / length2, 0, 1);
          if (Math.hypot(x + 0.5 - (a[0] + t * dx), y + 0.5 - (a[1] + t * dy)) <= radius) out[y * width + x] = value;
        }
      }
    }
  }
}

/** The region as a picture of `width` by `height` pixels: 255 where it is marked and 0 elsewhere, one byte a pixel. The operations are applied in order, so an erase takes away what was
 *  marked before it. `base` is a region that was already there (the mask of an earlier edit, loaded from the server): the operations are drawn over it, and it is read as black and white
 *  (half brightness or more is marked) and not changed. */
export function rasterize(ops: readonly MaskOp[], width: number, height: number, base?: Uint8Array | null): Uint8Array {
  const out = base && base.length === width * height ? Uint8Array.from(base, (value) => (value >= 128 ? 255 : 0)) : new Uint8Array(width * height);
  for (const op of ops) applyOp(out, op, width, height);
  return out;
}

/** The share of the picture that is marked, 0 to 1. */
export function coverage(mask: Uint8Array): number {
  if (mask.length === 0) return 0;
  let marked = 0;
  for (const value of mask) if (value >= 128) marked++;
  return marked / mask.length;
}

/** The region as RGBA bytes for a picture file: white where marked, black elsewhere, fully opaque (a mask a person can open and see). */
export function toRgba(mask: Uint8Array): Uint8ClampedArray<ArrayBuffer> {
  const out = new Uint8ClampedArray(mask.length * 4);
  for (let i = 0; i < mask.length; i++) {
    const value = mask[i] >= 128 ? 255 : 0;
    out[i * 4] = out[i * 4 + 1] = out[i * 4 + 2] = value;
    out[i * 4 + 3] = 255;
  }
  return out;
}

/** The region read back from a mask picture's RGBA bytes (the red channel, as a mask is grey), for a region that came from the server. A pixel is marked at half brightness or more, and a
 *  transparent one is not marked. */
export function fromRgba(data: ArrayLike<number>): Uint8Array {
  const out = new Uint8Array(data.length / 4);
  for (let i = 0; i < out.length; i++) out[i] = data[i * 4 + 3] >= 128 && data[i * 4] >= 128 ? 255 : 0;
  return out;
}

// ---------------------------------------------------------------- the edge
/** How hard the edge of the change is. Hard: the model's drawing stops at the line (a seam may show); Soft: it blends in (the default); Very soft: it fades out over a wide margin. */
export type Edge = "hard" | "soft" | "very-soft";
export const EDGES: ReadonlyArray<{ id: Edge; label: string; hint: string }> = [
  { id: "hard", label: "Hard", hint: "the change stops at your line; a seam may show" },
  { id: "soft", label: "Soft", hint: "the change blends into the picture (recommended)" },
  { id: "very-soft", label: "Very soft", hint: "the change fades out over a wide margin" },
];
export const DEFAULT_EDGE: Edge = "soft";

export interface EdgeLimits {
  grow: { min: number; max: number; default: number };
  feather: { min: number; max: number; default: number };
  big_edge_divisor?: number; // on a TIFF master the edge may be up to the long side over this (the server's `localedit.BIG_EDGE_DIVISOR`)
}

/** The size the mask is made at: `workSize` at the long side that suits the picture (a TIFF master gets the larger). */
export function workSizeFor(width: number, height: number, master: boolean): { width: number; height: number } {
  return workSize(width, height, master ? MASTER_WORK_LONG_SIDE : WORK_LONG_SIDE);
}

/** The limits of the edge for this picture: the server's, and for a TIFF master the wider ones it allows (a sixteenth of the long side, at most `EDGE_CAP`, never less than the ordinary limit): 64 pixels
 *  are a hair on a picture a hundred megapixels big. The same rule as the server's `localedit.edge_limit`, so a request made from these is never refused for its edge. */
export function edgeLimitsFor(limits: EdgeLimits, width: number, height: number, master: boolean): EdgeLimits {
  if (!master || !limits.big_edge_divisor) return limits;
  const max = Math.max(limits.grow.max, Math.min(EDGE_CAP, Math.floor(Math.max(width, height) / limits.big_edge_divisor)));
  return { ...limits, grow: { ...limits.grow, max }, feather: { ...limits.feather, max } };
}

/** The grow and the feather (in pixels of the picture being edited) for an edge, scaled to the picture: 1024 pixels on the long side with Soft is the server's own default (8 and 12), a
 *  larger picture takes a proportionally wider edge, and the limits of the server are never passed. */
export function edgeFor(edge: Edge, width: number, height: number, limits: EdgeLimits): { grow: number; feather: number } {
  const long = Math.max(width, height, 1);
  const [grow, feather] = edge === "hard" ? [long / 512, 0] : edge === "soft" ? [long / 128, long / 85] : [long / 64, long / 32];
  return {
    grow: clamp(Math.round(grow), edge === "hard" ? Math.max(1, limits.grow.min) : limits.grow.min, limits.grow.max),
    feather: clamp(Math.round(feather), limits.feather.min, limits.feather.max), // (a hard edge has none: its feather above is 0, unless the server's smallest is more)
  };
}

/** The `local_edit` option of a request for an edit with the picture at `base` (1-based) marked. */
export function localEditOption(base: number, edge: Edge, width: number, height: number, limits: EdgeLimits): { base: number; grow: number; feather: number } {
  return { base, ...edgeFor(edge, width, height, limits) };
}

/** Which edge a request's grow and feather correspond to, for a run that is used again (the nearest of the three for the picture's size). */
export function edgeOf(option: { grow: number; feather: number }, width: number, height: number, limits: EdgeLimits): Edge {
  let best: Edge = DEFAULT_EDGE;
  let distance = Infinity;
  for (const { id } of EDGES) {
    const candidate = edgeFor(id, width, height, limits);
    const gap = Math.abs(candidate.grow - option.grow) + Math.abs(candidate.feather - option.feather);
    if (gap < distance) [best, distance] = [id, gap];
  }
  return best;
}

// ---------------------------------------------------------------- words
/** What the marks are, for the line under the picture and a screen reader: "Nothing marked yet", or how much of the picture is marked. */
export function markedWords(share: number, marks: number): string {
  if (share <= 0) return marks > 0 ? "Nothing is marked (everything was erased)." : "Nothing is marked yet.";
  const percent = share < 0.01 ? "less than 1%" : `about ${Math.round(share * 100)}%`;
  return `${percent} of the picture is marked, in ${marks} ${marks === 1 ? "mark" : "marks"}.`;
}

/** How much of the picture may be marked for an edit to be worth doing as a local one: a region that covers nearly all of it is the ordinary edit, and the page says so. */
export const MOSTLY_ALL = 0.9;
