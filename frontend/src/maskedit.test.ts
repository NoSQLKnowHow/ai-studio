// The mask editor's rules (DESIGN.md §48.5, criteria 521 to 524), on exact pixels: what a mark covers, undo and redo, the edge for a picture's size, and the words.
import { describe, expect, it } from "vitest";
import {
  BRUSH_MAX, BRUSH_MIN, DEFAULT_EDGE, EDGES, addOp, canRedo, canUndo, circleOp, clearAll, coverage, edgeFor, edgeOf, emptyHistory, extendStroke, fromRgba, isMeaningful, localEditOption,
  markedWords, rasterize, rectFromPercent, rectOp, redo, startStroke, toRgba, undo, workSize, type EdgeLimits, type MaskOp,
} from "./maskedit";

const LIMITS: EdgeLimits = { grow: { min: 0, max: 64, default: 8 }, feather: { min: 0, max: 64, default: 12 } };
const W = 40;
const H = 30;

/** The marked pixels as rows of text, for reading a mask at a glance in a failure. */
const picture = (mask: Uint8Array, width = W, height = H) => Array.from({ length: height }, (_, y) => Array.from({ length: width }, (_, x) => (mask[y * width + x] ? "#" : ".")).join("")).join("\n");
const marked = (mask: Uint8Array) => mask.reduce((n, v) => n + (v ? 1 : 0), 0);

describe("the size a mask is made at", () => {
  it("keeps the picture's shape and never goes above the long side", () => {
    expect(workSize(2752, 1536)).toEqual({ width: 1024, height: 572 }); // 1536 * 1024 / 2752 = 571.5
    expect(workSize(800, 600)).toEqual({ width: 800, height: 600 }); // a small picture is not made bigger
    expect(workSize(1500, 3000, 512)).toEqual({ width: 256, height: 512 });
    expect(workSize(1, 5000)).toEqual({ width: 1, height: 1024 }); // never less than a pixel
  });
});

describe("a rectangle", () => {
  it("marks the pixels whose centres are inside it, exactly", () => {
    const mask = rasterize([rectOp([0.25, 0.2], [0.75, 0.6], false)], W, H);
    const left = 10, right = 30, top = 6, bottom = 18; // 0.25 * 40, 0.75 * 40, 0.2 * 30, 0.6 * 30
    expect(marked(mask)).toBe((right - left) * (bottom - top));
    expect(mask[top * W + left]).toBe(255);
    expect(mask[(bottom - 1) * W + right - 1]).toBe(255);
    expect(mask[(top - 1) * W + left]).toBe(0);
    expect(mask[bottom * W + left]).toBe(0);
    expect(mask[top * W + left - 1]).toBe(0);
    expect(mask[top * W + right]).toBe(0);
  });
  it("is the same whichever corner it was dragged from", () => {
    const one = rectOp([0.75, 0.6], [0.25, 0.2], false);
    expect(one).toEqual(rectOp([0.25, 0.2], [0.75, 0.6], false));
    expect(rectOp([-1, -1], [2, 2], false)).toMatchObject({ x0: 0, y0: 0, x1: 1, y1: 1 }); // what is dragged off the picture is cut at its edge
  });
  it("from four percentages is refused unless it is a rectangle on the picture", () => {
    expect(rectFromPercent(25, 20, 75, 60)).toEqual(rectOp([0.25, 0.2], [0.75, 0.6], false));
    for (const bad of [[75, 0, 25, 100], [0, 60, 100, 20], [0, 0, 0, 100], [-1, 0, 50, 50], [0, 0, 101, 50], [Number.NaN, 0, 50, 50]]) {
      expect(rectFromPercent(bad[0], bad[1], bad[2], bad[3])).toBeNull();
    }
  });
});

describe("a circle", () => {
  it("is round on the picture whatever its shape, about as big as its area says", () => {
    const op = circleOp([0.5, 0.5], [0.5, 0.5 + 8 / H], W, H, false); // a radius of 8 pixels drawn straight down
    expect(op).toMatchObject({ kind: "ellipse", cx: 0.5, cy: 0.5 });
    expect((op as { rx: number }).rx).toBeCloseTo(8 / W, 12);
    expect((op as { ry: number }).ry).toBeCloseTo(8 / H, 12);
    const area = marked(rasterize([op], W, H));
    expect(Math.abs(area - Math.PI * 64)).toBeLessThan(Math.PI * 64 * 0.05); // within 5% of pi r squared
  });
  it("is the same when drawn to the side as straight down", () => {
    const down = rasterize([circleOp([0.5, 0.5], [0.5, 0.5 + 6 / H], W, H, false)], W, H);
    const side = rasterize([circleOp([0.5, 0.5], [0.5 + 6 / W, 0.5], W, H, false)], W, H);
    expect(picture(side)).toBe(picture(down));
  });
  it("is symmetrical about its centre", () => {
    const rows = picture(rasterize([circleOp([0.5, 0.5], [0.5 + 9 / W, 0.5], W, H, false)], W, H)).split("\n");
    expect(rows).toEqual([...rows].reverse());
    rows.forEach((row) => expect(row).toBe([...row].reverse().join("")));
  });
  it("marks nothing at no size, and the pixels it does mark are inside the picture however far it is dragged", () => {
    expect(marked(rasterize([circleOp([0.5, 0.5], [0.5, 0.5], W, H, false)], W, H))).toBe(0);
    const big = rasterize([circleOp([0.9, 0.9], [0.0, 0.0], W, H, false)], W, H);
    expect(big.length).toBe(W * H);
    expect(marked(big)).toBeGreaterThan(0);
  });
});

describe("a brush", () => {
  it("one dab is a disc of the radius, as a fraction of the long side", () => {
    const mask = rasterize([startStroke([0.5, 0.5], 0.1, false)], W, H); // radius 0.1 * 40 = 4 pixels
    expect(Math.abs(marked(mask) - Math.PI * 16)).toBeLessThan(Math.PI * 16 * 0.1);
    expect(mask[15 * W + 20]).toBe(255);
    expect(mask[0]).toBe(0);
  });
  it("a stroke covers every pixel within the radius of the line it was dragged along, and none beyond", () => {
    let op = startStroke([0.1, 0.5], 0.05, false); // radius 2 pixels
    for (const x of [0.3, 0.5, 0.7, 0.9]) op = extendStroke(op, [x, 0.5], W, H);
    const mask = rasterize([op], W, H);
    for (let y = 0; y < H; y++) {
      for (let x = 0; x < W; x++) {
        const along = x + 0.5 >= 4 - 2 && x + 0.5 <= 36 + 2;
        const dy = Math.abs(y + 0.5 - 15);
        const inside = dy <= 2 && along && (x + 0.5 >= 4 && x + 0.5 <= 36 ? true : Math.hypot(x + 0.5 - (x + 0.5 < 4 ? 4 : 36), dy) <= 2);
        expect(mask[y * W + x] === 255, `pixel ${x},${y}`).toBe(inside);
      }
    }
  });
  it("is cut to the picture's edge and keeps its radius within the limits", () => {
    expect(marked(rasterize([startStroke([0, 0], 0.1, false)], W, H))).toBeGreaterThan(0); // a dab in the corner is a quarter of a disc
    expect(startStroke([0.5, 0.5], 5, false)).toMatchObject({ radius: BRUSH_MAX });
    expect(startStroke([0.5, 0.5], 0, false)).toMatchObject({ radius: BRUSH_MIN });
    expect(startStroke([2, -2], 0.05, false)).toMatchObject({ points: [[1, 0]] });
  });
  it("does not keep a point the pointer has hardly moved from, but keeps one that has moved", () => {
    let op = startStroke([0.5, 0.5], 0.1, false); // a quarter of a brush is one pixel here
    op = extendStroke(op, [0.5 + 0.5 / W, 0.5], W, H); // half a pixel
    expect(op).toMatchObject({ points: [[0.5, 0.5]] });
    op = extendStroke(op, [0.5 + 3 / W, 0.5], W, H);
    expect((op as { points: unknown[] }).points).toHaveLength(2);
  });
});

describe("the operations in order", () => {
  it("an erase takes away what was marked before it and a mark after it comes back", () => {
    const ops: MaskOp[] = [rectOp([0, 0], [1, 1], false), rectOp([0.25, 0.25], [0.75, 0.75], true)];
    const ring = rasterize(ops, W, H);
    expect(ring[15 * W + 20]).toBe(0);
    expect(ring[1 * W + 1]).toBe(255);
    expect(rasterize([...ops, rectOp([0.4, 0.4], [0.6, 0.6], false)], W, H)[15 * W + 20]).toBe(255);
  });
  it("all marks everything and clearing erases everything", () => {
    expect(marked(rasterize([{ kind: "all", erase: false }], W, H))).toBe(W * H);
    expect(marked(rasterize(clearAll(addOp(emptyHistory, rectOp([0, 0], [1, 1], false))).ops, W, H))).toBe(0);
  });
  it("draws over a region that was already there (the mask of an earlier edit) and treats it as black and white", () => {
    const base = new Uint8Array(W * H);
    base[0] = 255;
    base[1] = 127; // not marked: under half
    base[2] = 200; // marked
    const mask = rasterize([rectOp([0.5, 0.5], [1, 1], false)], W, H, base);
    expect([mask[0], mask[1], mask[2]]).toEqual([255, 0, 255]);
    expect(marked(mask)).toBe(2 + 20 * 15);
    expect(rasterize([], W, H, new Uint8Array(3))).toEqual(new Uint8Array(W * H)); // a base of the wrong size is not used
  });
  it("does not change the base it was given", () => {
    const base = new Uint8Array(W * H);
    rasterize([{ kind: "all", erase: false }], W, H, base);
    expect(marked(base)).toBe(0);
  });
});

describe("undo and redo", () => {
  const a = rectOp([0, 0], [0.5, 0.5], false);
  const b = rectOp([0.5, 0.5], [1, 1], false);
  it("take back and bring back the last mark, in order", () => {
    let h = addOp(addOp(emptyHistory, a), b);
    expect(canUndo(h)).toBe(true);
    expect(canRedo(h)).toBe(false);
    h = undo(h);
    expect(h.ops).toEqual([a]);
    expect(canRedo(h)).toBe(true);
    h = undo(h);
    expect(h.ops).toEqual([]);
    expect(undo(h)).toBe(h); // nothing to undo: unchanged
    h = redo(redo(h));
    expect(h.ops).toEqual([a, b]);
    expect(redo(h)).toBe(h);
  });
  it("a new mark ends what could have been redone", () => {
    const h = addOp(undo(addOp(addOp(emptyHistory, a), b)), a);
    expect(h.ops).toEqual([a, a]);
    expect(canRedo(h)).toBe(false);
  });
  it("Clear can be undone", () => {
    const marks = addOp(emptyHistory, a);
    const cleared = clearAll(marks);
    expect(marked(rasterize(cleared.ops, W, H))).toBe(0);
    expect(marked(rasterize(undo(cleared).ops, W, H))).toBe(marked(rasterize(marks.ops, W, H)));
  });
  it("any run of marks, undos and redos agrees at every step with two plain lists (done, and undone)", () => {
    let seed = 7;
    const random = () => (seed = (seed * 1103515245 + 12345) % 2147483648) / 2147483648;
    for (let round = 0; round < 40; round++) {
      let h = emptyHistory;
      const done: MaskOp[] = []; // the reference: what a person expects, kept the plainest way there is
      const undone: MaskOp[] = [];
      for (let step = 0; step < 14; step++) {
        const pick = random();
        if (pick < 0.55) {
          const op = random() < 0.5 ? rectOp([random(), random()], [random(), random()], random() < 0.3) : circleOp([random(), random()], [random(), random()], W, H, random() < 0.3);
          h = addOp(h, op);
          done.push(op);
          undone.length = 0;
        } else if (pick < 0.8) {
          h = undo(h);
          const last = done.pop();
          if (last) undone.push(last);
        } else {
          h = redo(h);
          const last = undone.pop();
          if (last) done.push(last);
        }
        expect(h.ops).toEqual(done);
        expect(h.undone).toEqual(undone);
        expect(canUndo(h)).toBe(done.length > 0);
        expect(canRedo(h)).toBe(undone.length > 0);
      }
    }
  });
});

describe("what is worth keeping", () => {
  it("a mark with no size is not", () => {
    expect(isMeaningful(rectOp([0.5, 0.5], [0.5, 0.5], false), W, H)).toBe(false);
    expect(isMeaningful(rectOp([0.5, 0.5], [0.5 + 0.5 / W, 0.9], false), W, H)).toBe(false); // half a pixel wide
    expect(isMeaningful(rectOp([0.1, 0.1], [0.9, 0.9], false), W, H)).toBe(true);
    expect(isMeaningful(circleOp([0.5, 0.5], [0.5, 0.5], W, H, false), W, H)).toBe(false);
    expect(isMeaningful(circleOp([0.5, 0.5], [0.7, 0.5], W, H, false), W, H)).toBe(true);
    expect(isMeaningful(startStroke([0.5, 0.5], 0.01, false), W, H)).toBe(true);
    expect(isMeaningful({ kind: "all", erase: true }, W, H)).toBe(true);
  });
});

describe("the picture file", () => {
  it("is white where marked and black elsewhere, opaque, and reads back the same", () => {
    const mask = rasterize([rectOp([0, 0], [0.5, 1], false)], W, H);
    const rgba = toRgba(mask);
    expect(rgba.length).toBe(W * H * 4);
    expect(Array.from(rgba.slice(0, 4))).toEqual([255, 255, 255, 255]);
    expect(Array.from(rgba.slice((W - 1) * 4, W * 4))).toEqual([0, 0, 0, 255]);
    expect(Array.from(fromRgba(rgba))).toEqual(Array.from(mask));
  });
  it("a transparent pixel of a mask from the server is not marked, and grey is cut at half", () => {
    expect(Array.from(fromRgba([255, 255, 255, 0, 127, 127, 127, 255, 128, 128, 128, 255]))).toEqual([0, 0, 255]);
  });
  it("the share marked", () => {
    expect(coverage(new Uint8Array(0))).toBe(0);
    expect(coverage(rasterize([rectOp([0, 0], [0.5, 1], false)], W, H))).toBe(0.5);
  });
});

describe("the edge", () => {
  it("Soft at 1024 pixels is the server's own default", () => {
    expect(edgeFor("soft", 1024, 768, LIMITS)).toEqual({ grow: LIMITS.grow.default, feather: LIMITS.feather.default });
  });
  it("is wider for a larger picture and the three kinds are in order of softness", () => {
    for (const size of [512, 1024, 2752]) {
      const [hard, soft, very] = EDGES.map((e) => edgeFor(e.id, size, size / 2, LIMITS));
      expect(hard.feather).toBe(0);
      expect(hard.grow).toBeGreaterThanOrEqual(1);
      expect(soft.feather).toBeGreaterThan(0);
      expect(very.feather).toBeGreaterThan(soft.feather);
      expect(very.grow).toBeGreaterThan(soft.grow);
    }
    expect(edgeFor("soft", 2752, 1536, LIMITS).grow).toBeGreaterThan(edgeFor("soft", 1024, 576, LIMITS).grow);
  });
  it("never passes the limits the server says", () => {
    expect(edgeFor("very-soft", 20000, 20000, LIMITS)).toEqual({ grow: 64, feather: 64 });
    expect(edgeFor("hard", 1, 1, LIMITS).grow).toBe(1);
    expect(edgeFor("hard", 4000, 3000, { grow: { min: 0, max: 5, default: 5 }, feather: { min: 0, max: 5, default: 5 } }).grow).toBe(5);
  });
  it("makes the option of a request, and is read back as the nearest of the three", () => {
    expect(localEditOption(2, "soft", 1024, 768, LIMITS)).toEqual({ base: 2, grow: 8, feather: 12 });
    for (const { id } of EDGES) expect(edgeOf(edgeFor(id, 2752, 1536, LIMITS), 2752, 1536, LIMITS)).toBe(id);
    expect(edgeOf({ grow: 9, feather: 11 }, 1024, 768, LIMITS)).toBe(DEFAULT_EDGE);
  });
});

describe("the words", () => {
  it("say how much is marked", () => {
    expect(markedWords(0, 0)).toBe("Nothing is marked yet.");
    expect(markedWords(0, 3)).toBe("Nothing is marked (everything was erased).");
    expect(markedWords(0.004, 1)).toBe("less than 1% of the picture is marked, in 1 mark.");
    expect(markedWords(0.256, 3)).toBe("about 26% of the picture is marked, in 3 marks.");
  });
});
