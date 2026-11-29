import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MaskEditor } from "./components/MaskEditor";
import { coverage, rasterize, rectOp } from "./maskedit";
import type { MaskResult, TrayMask } from "./tray";

// The mask editor as a person uses it (DESIGN.md §48.5, criteria 521 to 524), in the browser stand-in: the pointer, the tools, undo and redo, the by-numbers rectangle, the edge, Done and
// Cancel. The canvas itself does not exist here (what is drawn on it is the rules' own, tested on pixels in maskedit.test.ts, and seen in a real browser in e2e/localedit.spec.ts), so the
// editor is given stand-ins for the two things that need a browser: making the PNG, and reading an earlier mask picture.

afterEach(cleanup);

const W = 400;
const H = 300;
/** The picture on screen is 200 by 150 at the top left of the window, so a pointer at (x, y) is at (x/200, y/150) of the picture. */
beforeEach(() => {
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockReturnValue({ left: 0, top: 0, right: 200, bottom: 150, width: 200, height: 150, x: 0, y: 0, toJSON: () => ({}) });
  HTMLElement.prototype.setPointerCapture = vi.fn();
  HTMLElement.prototype.releasePointerCapture = vi.fn();
});

type Calls = { done: MaskResult[]; cancel: number; encoded: Array<{ mask: Uint8Array; width: number; height: number }> };
function open(over: { initial?: TrayMask | null; loadRegion?: (url: string, w: number, h: number) => Promise<Uint8Array> } = {}) {
  const calls: Calls = { done: [], cancel: 0, encoded: [] };
  const view = render(
    <MaskEditor
      open label="Image 1: lighthouse.png" pictureUrl="/i/lighthouse.png" width={W} height={H} initial={over.initial ?? null}
      onDone={(result) => calls.done.push(result)} onCancel={() => { calls.cancel++; }}
      encode={async (mask, width, height) => { calls.encoded.push({ mask: mask.slice(), width, height }); return new Blob(["png"], { type: "image/png" }); }}
      loadRegion={over.loadRegion} />,
  );
  return { calls, view };
}
const canvas = () => screen.getByTestId("mask-canvas");
const status = () => screen.getByTestId("mask-status").textContent;
const drag = (from: [number, number], to: [number, number], via: Array<[number, number]> = []) => {
  const at = ([x, y]: [number, number]) => ({ clientX: x, clientY: y, pointerId: 1, pointerType: "mouse", button: 0 });
  fireEvent.pointerDown(canvas(), at(from));
  via.forEach((point) => fireEvent.pointerMove(canvas(), at(point)));
  fireEvent.pointerMove(canvas(), at(to));
  fireEvent.pointerUp(canvas(), at(to));
};
const tool = (name: string) => fireEvent.click(document.querySelector(`[data-tool="${name}"]`)!);
const action = (name: string) => document.querySelector<HTMLButtonElement>(`[data-action="${name}"]`)!;

describe("opening", () => {
  it("names the picture, says nothing is marked, and cannot be finished until something is", () => {
    open();
    expect(screen.getByRole("dialog", { name: /Mark the part to change/ })).toBeTruthy();
    expect(screen.getByTestId("mask-label").textContent).toBe("Image 1: lighthouse.png");
    expect(status()).toBe("Nothing is marked yet.");
    expect(action("done").disabled).toBe(true);
    expect(action("undo").disabled).toBe(true);
    expect(action("redo").disabled).toBe(true);
    expect(action("clear").disabled).toBe(true);
  });

  it("says that only the marked part changes", () => {
    open();
    expect(screen.getByText(/Only that part can change/)).toBeTruthy();
  });
});

describe("marking with the pointer", () => {
  it("a rectangle dragged corner to corner marks that part, in words and in what is finished", async () => {
    const { calls } = open();
    tool("rect");
    drag([50, 37.5], [150, 112.5]); // the middle half of the picture each way
    expect(status()).toBe("about 25% of the picture is marked, in 1 mark.");
    expect(action("done").disabled).toBe(false);
    fireEvent.click(action("done"));
    await waitFor(() => expect(calls.done).toHaveLength(1));
    const { work, edge, share, blob } = calls.done[0];
    expect(work).toEqual({ width: 400, height: 300 });
    expect(edge).toBe("soft");
    expect(share).toBeCloseTo(0.25, 2);
    expect(blob.type).toBe("image/png");
    expect(calls.done[0].history.ops).toEqual([rectOp([0.25, 0.25], [0.75, 0.75], false)]);
    expect(calls.encoded[0]).toMatchObject({ width: 400, height: 300 });
    expect(Array.from(calls.encoded[0].mask)).toEqual(Array.from(rasterize([rectOp([0.25, 0.25], [0.75, 0.75], false)], 400, 300))); // the file is the region, exactly
  });

  it("a circle is dragged from its centre out", () => {
    open();
    tool("circle");
    drag([100, 75], [100, 75 + 30]); // a radius of 30 screen pixels is 60 picture pixels: about 11,300 of the 120,000
    expect(status()).toMatch(/^about 9% of the picture is marked, in 1 mark\.$/);
  });

  it("a brush stroke marks along the pointer, and a click is a dab", () => {
    open();
    drag([20, 20], [180, 20], [[60, 20], [100, 20], [140, 20]]);
    expect(status()).toMatch(/of the picture is marked, in 1 mark\./);
    cleanup();
    open();
    fireEvent.pointerDown(canvas(), { clientX: 100, clientY: 75, pointerId: 1, pointerType: "mouse", button: 0 });
    fireEvent.pointerUp(canvas(), { clientX: 100, clientY: 75, pointerId: 1, pointerType: "mouse", button: 0 });
    expect(status()).toMatch(/of the picture is marked, in 1 mark\./);
  });

  it("a click with the Circle or the Rectangle marks nothing and leaves nothing to undo", () => {
    open();
    tool("rect");
    drag([100, 75], [100, 75]);
    tool("circle");
    drag([100, 75], [100, 75]);
    expect(status()).toBe("Nothing is marked yet.");
    expect(action("undo").disabled).toBe(true);
  });

  it("only the main button of a mouse marks", () => {
    open();
    fireEvent.pointerDown(canvas(), { clientX: 100, clientY: 75, pointerId: 1, pointerType: "mouse", button: 2 });
    fireEvent.pointerUp(canvas(), { clientX: 100, clientY: 75, pointerId: 1, pointerType: "mouse", button: 2 });
    expect(status()).toBe("Nothing is marked yet.");
  });

  it("a pointer cancelled in the middle of a mark leaves no mark", () => {
    open();
    tool("rect");
    fireEvent.pointerDown(canvas(), { clientX: 10, clientY: 10, pointerId: 1, pointerType: "touch", button: 0 });
    fireEvent.pointerMove(canvas(), { clientX: 190, clientY: 140, pointerId: 1, pointerType: "touch" });
    fireEvent.pointerCancel(canvas(), { pointerId: 1 });
    fireEvent.pointerUp(canvas(), { clientX: 190, clientY: 140, pointerId: 1, pointerType: "touch" });
    expect(status()).toBe("Nothing is marked yet.");
  });
});

describe("erase, undo, redo and clear", () => {
  it("Erase takes away what was marked, and the words follow", () => {
    open();
    tool("rect");
    drag([0, 0], [200, 150]);
    expect(status()).toMatch(/^about 100%/);
    fireEvent.click(action("erase"));
    expect(action("erase").getAttribute("aria-pressed")).toBe("true");
    drag([50, 37.5], [150, 112.5]);
    expect(status()).toBe("about 75% of the picture is marked, in 2 marks.");
  });

  it("Undo and Redo walk back and forward through the marks", () => {
    open();
    tool("rect");
    drag([0, 0], [100, 75]);
    drag([100, 75], [200, 150]);
    expect(status()).toBe("about 50% of the picture is marked, in 2 marks.");
    fireEvent.click(action("undo"));
    expect(status()).toBe("about 25% of the picture is marked, in 1 mark.");
    expect(action("redo").disabled).toBe(false);
    fireEvent.click(action("redo"));
    expect(status()).toBe("about 50% of the picture is marked, in 2 marks.");
    fireEvent.click(action("undo"));
    fireEvent.click(action("undo"));
    expect(status()).toBe("Nothing is marked yet.");
    expect(action("undo").disabled).toBe(true);
  });

  it("Clear takes every mark away and can itself be undone", () => {
    open();
    tool("rect");
    drag([0, 0], [100, 75]);
    fireEvent.click(action("clear"));
    expect(status()).toBe("Nothing is marked (everything was erased).");
    expect(action("done").disabled).toBe(true);
    fireEvent.click(action("undo"));
    expect(status()).toBe("about 25% of the picture is marked, in 1 mark.");
  });

  it("the keyboard: B, C and R choose a tool, E erases, Ctrl+Z and Ctrl+Shift+Z undo and redo", () => {
    open();
    const editor = document.querySelector<HTMLElement>(".mask-editor")!;
    fireEvent.keyDown(editor, { key: "r" });
    expect(document.querySelector('[data-tool="rect"]')!.getAttribute("aria-pressed")).toBe("true");
    fireEvent.keyDown(editor, { key: "c" });
    expect(document.querySelector('[data-tool="circle"]')!.getAttribute("aria-pressed")).toBe("true");
    fireEvent.keyDown(editor, { key: "b" });
    expect(document.querySelector('[data-tool="brush"]')!.getAttribute("aria-pressed")).toBe("true");
    fireEvent.keyDown(editor, { key: "e" });
    expect(action("erase").getAttribute("aria-pressed")).toBe("true");
    fireEvent.keyDown(editor, { key: "e" });
    expect(action("erase").getAttribute("aria-pressed")).toBe("false");
    tool("rect");
    drag([0, 0], [100, 75]);
    fireEvent.keyDown(editor, { key: "z", ctrlKey: true });
    expect(status()).toBe("Nothing is marked yet.");
    fireEvent.keyDown(editor, { key: "z", ctrlKey: true, shiftKey: true });
    expect(status()).toBe("about 25% of the picture is marked, in 1 mark.");
    fireEvent.keyDown(editor, { key: "z", metaKey: true });
    fireEvent.keyDown(editor, { key: "y", ctrlKey: true });
    expect(status()).toBe("about 25% of the picture is marked, in 1 mark.");
  });

  it("a letter typed in a number box is a number, not a tool", () => {
    open();
    fireEvent.click(screen.getByText("Add a rectangle by numbers"));
    const left = screen.getByLabelText("Left %");
    fireEvent.keyDown(left, { key: "r" });
    expect(document.querySelector('[data-tool="rect"]')!.getAttribute("aria-pressed")).toBe("false");
  });
});

describe("a rectangle by numbers (for a person who cannot use a pointer)", () => {
  const fill = (values: [string, string, string, string]) => {
    ["Left %", "Top %", "Right %", "Bottom %"].forEach((label, i) => fireEvent.change(screen.getByLabelText(label), { target: { value: values[i] } }));
    fireEvent.click(action("add-rect"));
  };

  it("adds the rectangle, and it can be undone like any mark", () => {
    open();
    fill(["25", "25", "75", "75"]);
    expect(status()).toBe("about 25% of the picture is marked, in 1 mark.");
    fireEvent.click(action("undo"));
    expect(status()).toBe("Nothing is marked yet.");
  });

  it("refuses what is not a rectangle, in words, and adds nothing", () => {
    open();
    fill(["75", "25", "25", "75"]);
    expect(screen.getByRole("alert").textContent).toMatch(/four numbers from 0 to 100/);
    fill(["", "0", "50", "50"]);
    fill(["0", "0", "101", "50"]);
    expect(status()).toBe("Nothing is marked yet.");
  });

  it("takes the rectangle away when Erase is on", () => {
    open();
    fill(["0", "0", "100", "100"]);
    fireEvent.click(action("erase"));
    fill(["0", "0", "50", "100"]);
    expect(status()).toBe("about 50% of the picture is marked, in 2 marks.");
  });
});

describe("the edge", () => {
  it("is Soft until it is changed, and the choice is handed back", async () => {
    const { calls } = open();
    expect((screen.getByLabelText(/^Soft/) as HTMLInputElement).checked).toBe(true);
    fireEvent.click(screen.getByLabelText(/^Very soft/));
    tool("rect");
    drag([0, 0], [100, 75]);
    fireEvent.click(action("done"));
    await waitFor(() => expect(calls.done).toHaveLength(1));
    expect(calls.done[0].edge).toBe("very-soft");
  });

  it("says what each one means", () => {
    open();
    fireEvent.click(screen.getByLabelText(/^Hard/));
    expect(screen.getByText(/the change stops at your line; a seam may show/)).toBeTruthy();
  });
});

describe("nearly everything marked", () => {
  it("is said to be the same as an ordinary edit", () => {
    open();
    tool("rect");
    drag([0, 0], [200, 150]);
    expect(screen.getByText(/same as an ordinary edit/)).toBeTruthy();
    fireEvent.click(action("undo"));
    expect(screen.queryByText(/same as an ordinary edit/)).toBeNull();
  });
});

describe("finishing and giving up", () => {
  it("Cancel hands back nothing", () => {
    const { calls } = open();
    tool("rect");
    drag([0, 0], [100, 75]);
    fireEvent.click(action("cancel"));
    expect(calls.cancel).toBe(1);
    expect(calls.done).toEqual([]);
  });

  it("Escape gives up, once, and hands back nothing", () => {
    const { calls } = open();
    tool("rect");
    drag([0, 0], [100, 75]);
    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
    expect(calls.cancel).toBe(1);
    expect(calls.done).toEqual([]);
  });

  it("so does the close button", () => {
    const { calls } = open();
    fireEvent.click(screen.getByLabelText("Close without keeping the region"));
    expect(calls.cancel).toBe(1);
    expect(calls.done).toEqual([]);
  });

  it("a region that cannot be made into a picture is said, and the editor stays open with its marks", async () => {
    const calls: Calls = { done: [], cancel: 0, encoded: [] };
    render(<MaskEditor open label="x" pictureUrl="/p" width={W} height={H} initial={null} onDone={(r) => calls.done.push(r)} onCancel={() => undefined}
      encode={async () => { throw new Error("This browser cannot make the mask picture."); }} />);
    tool("rect");
    drag([0, 0], [100, 75]);
    fireEvent.click(action("done"));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toBe("This browser cannot make the mask picture."));
    expect(calls.done).toEqual([]);
    expect(status()).toBe("about 25% of the picture is marked, in 1 mark.");
    expect(action("done").disabled).toBe(false); // it can be tried again
  });
});

describe("opening a region that was marked before", () => {
  const earlier = (over: Partial<TrayMask> = {}): TrayMask => ({
    history: { ops: [rectOp([0, 0], [0.5, 0.5], false)], undone: [] }, base: null, work: { width: 400, height: 300 }, edge: "hard", share: 0.25, state: "ready", ref: { upload_id: "u" }, url: "blob:x", fromRun: false, ...over,
  });

  it("comes back with its marks, its edge and its undo", () => {
    open({ initial: earlier() });
    expect(status()).toBe("about 25% of the picture is marked, in 1 mark.");
    expect((screen.getByLabelText(/^Hard/) as HTMLInputElement).checked).toBe(true);
    expect(action("undo").disabled).toBe(false);
    fireEvent.click(action("undo"));
    expect(status()).toBe("Nothing is marked yet.");
  });

  it("a region from an earlier run is read from the server's picture first, and the person marks over it", async () => {
    const base = rasterize([rectOp([0, 0], [1, 0.5], false)], 400, 300);
    const loadRegion = vi.fn(async () => base);
    const { calls } = open({ initial: earlier({ history: { ops: [], undone: [] }, fromRun: true, share: null, url: "/i/mask.png" }), loadRegion });
    expect(status()).toBe("Reading the region of the earlier edit…");
    expect(action("done").disabled).toBe(true);
    await waitFor(() => expect(status()).toBe("about 50% of the picture is marked, in 0 marks."));
    expect(loadRegion).toHaveBeenCalledWith("/i/mask.png", 400, 300);
    tool("rect");
    drag([0, 75], [100, 150]);
    expect(status()).toMatch(/^about 75% of the picture is marked, in 1 mark\.$/);
    fireEvent.click(action("done"));
    await waitFor(() => expect(calls.done).toHaveLength(1));
    expect(coverage(calls.encoded[0].mask)).toBeCloseTo(0.75, 2);
    expect(calls.done[0].base).toEqual(base); // the earlier region travels with the marks, so that it is not read again
  });

  it("an earlier region that cannot be read is said, and the person can mark again", async () => {
    open({ initial: earlier({ history: { ops: [], undone: [] }, fromRun: true, share: null, url: "/gone.png" }), loadRegion: async () => { throw new Error("gone"); } });
    await waitFor(() => expect(screen.getByRole("alert").textContent).toMatch(/could not be read/));
    expect(status()).toBe("Nothing is marked yet.");
    expect(action("done").disabled).toBe(true);
  });
});
