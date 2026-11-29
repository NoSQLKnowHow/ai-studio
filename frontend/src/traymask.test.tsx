import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, uploadImage } from "./api";
import { CAPS, makeRun } from "./testdata";
import type { MaskResult } from "./tray";
import type { ImageRun, RunInput } from "./types";
import { useTray } from "./useTray";

// What the tray does with a region marked on a picture (DESIGN.md §48.5, criteria 523 to 526): it goes up like a picture, it is let go when it is replaced or taken off or the picture is
// removed (a staged file nobody will claim is deleted), an edit has only one, and when the run is sent the server's copy takes its place.

afterEach(() => cleanup());

type Upload = { promise: Promise<unknown>; abort: ReturnType<typeof vi.fn>; finish: (id: string) => void; fail: (error: unknown) => void };
const uploads: Upload[] = [];

vi.mock("./api", async (original) => ({
  ...(await original<typeof import("./api")>()),
  uploadImage: vi.fn(() => {
    let finish!: (id: string) => void;
    let fail!: (error: unknown) => void;
    const promise = new Promise((resolve, reject) => {
      finish = (id) => resolve({ upload_id: id, url: `/u/${id}`, thumb_url: `/t/${id}`, width: 100, height: 80, has_alpha: false });
      fail = reject;
    });
    const upload = { promise, abort: vi.fn(), finish, fail };
    uploads.push(upload);
    return upload;
  }),
  api: { ...(await original<typeof import("./api")>()).api, deleteUpload: vi.fn(() => Promise.resolve()) },
}));

beforeEach(() => {
  uploads.length = 0;
  vi.mocked(uploadImage).mockClear();
  vi.mocked(api.deleteUpload).mockClear();
  let n = 0;
  URL.createObjectURL = vi.fn(() => `blob:mask-${++n}`);
  URL.revokeObjectURL = vi.fn();
});

const result = (over: Partial<MaskResult> = {}): MaskResult => ({
  history: { ops: [{ kind: "rect", erase: false, x0: 0, y0: 0, x1: 0.5, y1: 0.5 }], undone: [] }, base: null, work: { width: 100, height: 80 }, edge: "soft", share: 0.25,
  blob: new Blob(["png"], { type: "image/png" }), ...over,
});
const known = (id: string) => ({ imageId: id, name: `${id}.png`, thumbUrl: `/t/${id}`, url: `/i/${id}`, width: 100, height: 80, hasAlpha: false });
const flush = () => act(async () => { await Promise.resolve(); await Promise.resolve(); });

function trayWith(...ids: string[]) {
  const hook = renderHook(() => useTray(CAPS));
  act(() => { hook.result.current.addKnown(ids.map(known)); });
  return hook;
}

describe("marking a region", () => {
  it("puts it on the picture, uploads it, and is ready to send when the upload is done", async () => {
    const { result: tray } = trayWith("a", "b");
    const key = tray.current.items[1].key;
    act(() => tray.current.setMask(key, result()));
    expect(tray.current.items[1].mask).toMatchObject({ state: "uploading", ref: null, edge: "soft", share: 0.25, url: "blob:mask-1" });
    expect(tray.current.items[0].mask).toBeFalsy();
    expect(uploadImage).toHaveBeenCalledTimes(1);
    expect(tray.current.announcement).toBe("Region marked on image 2.");
    act(() => uploads[0].finish("up-mask"));
    await flush();
    expect(tray.current.items[1].mask).toMatchObject({ state: "ready", ref: { upload_id: "up-mask" } });
  });

  it("an edit has one region: marking another picture takes the first one off, and lets its file go", async () => {
    const { result: tray } = trayWith("a", "b");
    const [a, b] = tray.current.items.map((item) => item.key);
    act(() => tray.current.setMask(a, result()));
    act(() => uploads[0].finish("up-first"));
    await flush();
    act(() => tray.current.setMask(b, result()));
    expect(tray.current.items.map((item) => !!item.mask)).toEqual([false, true]);
    expect(api.deleteUpload).toHaveBeenCalledWith("up-first"); // the staged file nobody will claim is deleted
    expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:mask-1");
  });

  it("marking the same picture again replaces the region, and a first upload that is still going is stopped", () => {
    const { result: tray } = trayWith("a");
    const key = tray.current.items[0].key;
    act(() => tray.current.setMask(key, result()));
    act(() => tray.current.setMask(key, result({ edge: "hard" })));
    expect(uploads[0].abort).toHaveBeenCalled();
    expect(tray.current.items[0].mask).toMatchObject({ edge: "hard", url: "blob:mask-2" });
  });

  it("an upload that lands after the region was changed is deleted and does not become the region", async () => {
    const { result: tray } = trayWith("a");
    const key = tray.current.items[0].key;
    act(() => tray.current.setMask(key, result()));
    act(() => tray.current.clearMask(key));
    act(() => uploads[0].finish("up-late"));
    await flush();
    expect(tray.current.items[0].mask).toBeNull();
    expect(api.deleteUpload).toHaveBeenCalledWith("up-late");
  });

  it("taking the region off, or removing its picture, lets it go", async () => {
    const { result: tray } = trayWith("a", "b");
    const [a, b] = tray.current.items.map((item) => item.key);
    act(() => tray.current.setMask(a, result()));
    act(() => uploads[0].finish("up-1"));
    await flush();
    act(() => tray.current.clearMask(a));
    expect(tray.current.items[0].mask).toBeNull();
    expect(api.deleteUpload).toHaveBeenCalledWith("up-1");
    expect(tray.current.announcement).toBe("Region taken off image 1.");
    act(() => tray.current.setMask(b, result()));
    act(() => uploads[1].finish("up-2"));
    await flush();
    act(() => tray.current.remove(b));
    expect(api.deleteUpload).toHaveBeenCalledWith("up-2");
  });

  it("a region that could not be uploaded is dropped, and said in a note", async () => {
    const { result: tray } = trayWith("a");
    act(() => tray.current.setMask(tray.current.items[0].key, result()));
    act(() => uploads[0].fail(new Error("the disk is full")));
    await flush();
    expect(tray.current.items[0].mask).toBeNull();
    expect(tray.current.notes.map((n) => n.text)).toEqual(["The marked region could not be uploaded: the disk is full"]);
  });
});

describe("after the edit is sent", () => {
  const input = (position: number, role: RunInput["role"], id: string): RunInput => ({
    position, role, id, width: 100, height: 80, has_alpha: false, url: `/i/${id}`, thumb_url: `/t/${id}`,
  } as RunInput);
  const sent = (...inputs: RunInput[]): ImageRun => ({ ...makeRun({ mode: "edit" }), inputs } as ImageRun);

  it("points at the server's copies: the pictures, and the mask on the picture it was marked on", async () => {
    const { result: tray } = trayWith("a", "b");
    const [a] = tray.current.items.map((item) => item.key);
    act(() => tray.current.setMask(a, result()));
    act(() => uploads[0].finish("up-mask"));
    await flush();
    act(() => tray.current.adoptRun(sent(input(1, "reference", "ia"), input(2, "reference", "ib"), input(3, "mask", "im"))));
    expect(tray.current.items.map((item) => item.ref)).toEqual([{ image_id: "ia" }, { image_id: "ib" }]);
    expect(tray.current.items[0].mask).toMatchObject({ state: "ready", ref: { image_id: "im" }, url: "/i/im" });
    expect(tray.current.items[0].mask?.history.ops).toHaveLength(1); // the marks are kept: the editor can open it with its undo
    expect(tray.current.items[1].mask).toBeFalsy();
    expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:mask-1");
  });

  it("a run with more inputs than pictures (its mask) is not mistaken for a different tray", () => {
    const { result: tray } = trayWith("a");
    act(() => tray.current.adoptRun(sent(input(1, "reference", "ia"), input(2, "mask", "im"))));
    expect(tray.current.items[0].ref).toEqual({ image_id: "ia" });
  });
});

describe("using a run again", () => {
  it("brings the region back on the picture it was marked on, as the server's copy, to be read when the editor is opened", () => {
    const { result: tray } = renderHook(() => useTray(CAPS));
    const mask = { position: 2, role: "mask", id: "im", width: 100, height: 80, has_alpha: false, url: "/i/im", thumb_url: "/t/im" } as RunInput;
    act(() => { tray.current.replaceWith([known("a"), known("b")], { index: 1, input: mask, edge: "very-soft" }); });
    expect(tray.current.items.map((item) => !!item.mask)).toEqual([false, true]);
    expect(tray.current.items[1].mask).toMatchObject({ fromRun: true, state: "ready", ref: { image_id: "im" }, url: "/i/im", edge: "very-soft", share: null });
  });

  it("brings nothing back when the run had no region", () => {
    const { result: tray } = renderHook(() => useTray(CAPS));
    act(() => { tray.current.replaceWith([known("a")]); });
    expect(tray.current.items[0].mask).toBeFalsy();
  });
});
