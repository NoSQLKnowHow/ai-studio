import { act, cleanup, fireEvent, render, renderHook, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { uploadImage } from "./api";
import { Lightbox } from "./components/Dialogs";
import { MaskEditor } from "./components/MaskEditor";
import { Tray } from "./components/Tray";
import { EDGE_CAP, MASTER_WORK_LONG_SIDE, WORK_LONG_SIDE, edgeLimitsFor, workSizeFor, type EdgeLimits } from "./maskedit";
import { masterDownload, masterSize, previewDownloadTitle } from "./master";
import { isTiffFile } from "./paste";
import { CAPS, makeImage, makeRun } from "./testdata";
import { edgeOfRun, localEditFor, masterItem, masterWords, megapixelsText, type TrayItem } from "./tray";
import type { Capabilities } from "./types";
import { useTray } from "./useTray";
import { viewerKnown, viewerItems } from "./viewer";

// Big TIFFs on the page (DESIGN.md §49, criteria 561 to 570). A TIFF is kept exactly as it is on the server; the page's part is to let one in (with a limit of its own, and no preview it cannot
// show), say plainly what it is, make the region on a finer mask, allow the wider edge a hundred-megapixel picture needs, and offer the TIFF to download. What these protect, in a person's terms:
//   - **a TIFF is not refused for being big** (it is judged by the TIFF limit, not the ordinary one), and an ordinary picture still is;
//   - **the tile says it is a TIFF kept as it is**, so nobody wonders whether the colours were touched;
//   - **the region is made at 2048 pixels for a master** (a mask pixel is several of the file's) **and the edge scales with the picture**, within what the server allows;
//   - **Download TIFF is there for a picture that has one, and for no other**, and the ordinary Download says it is a preview.

afterEach(cleanup);

const LIMITS: EdgeLimits = { grow: { min: 0, max: 64, default: 8 }, feather: { min: 0, max: 64, default: 12 }, big_edge_divisor: 16 };

// ------------------------------------------------------------------ the rules, as pure functions
describe("the mask's size and the edge's limits for a TIFF master", () => {
  it("makes the region at twice the detail for a master, and never larger than the picture", () => {
    expect(workSizeFor(4000, 3000, false)).toEqual({ width: WORK_LONG_SIDE, height: 768 });
    expect(workSizeFor(4000, 3000, true)).toEqual({ width: MASTER_WORK_LONG_SIDE, height: 1536 });
    expect(workSizeFor(1500, 1000, true)).toEqual({ width: 1500, height: 1000 }); // a small master is not scaled up
    expect(MASTER_WORK_LONG_SIDE).toBe(2 * WORK_LONG_SIDE);
  });

  it("allows an edge up to a sixteenth of the long side on a master: the server's rule, never less than 64 and never more than the cap", () => {
    expect(edgeLimitsFor(LIMITS, 11648, 8736, true).grow.max).toBe(728); // a hundred megapixel picture: 11648 / 16
    expect(edgeLimitsFor(LIMITS, 11648, 8736, true).feather.max).toBe(728);
    expect(edgeLimitsFor(LIMITS, 1500, 1000, true).grow.max).toBe(93); // floor(1500 / 16), as the server computes it
    expect(edgeLimitsFor(LIMITS, 800, 600, true).grow.max).toBe(64); // never less than the ordinary limit
    expect(edgeLimitsFor(LIMITS, 60000, 40000, true).grow.max).toBe(EDGE_CAP); // and never more than the cap
    expect(edgeLimitsFor(LIMITS, 11648, 8736, false)).toBe(LIMITS); // an ordinary picture is untouched
    const without: EdgeLimits = { grow: LIMITS.grow, feather: LIMITS.feather };
    expect(edgeLimitsFor(without, 11648, 8736, true)).toBe(without); // a server that does not say keeps the ordinary limits
  });

  it("scales the edge of the request to the master, so a Soft edge is as soft on a hundred megapixels as on one", () => {
    const base: Pick<TrayItem, "key" | "name" | "state" | "progress" | "ref" | "thumbUrl" | "previewUrl" | "hasAlpha" | "missing"> = {
      key: "a", name: "x.tif", state: "ready", progress: 1, ref: { upload_id: "u" }, thumbUrl: null, previewUrl: null, hasAlpha: false, missing: false,
    };
    const mask = { history: { ops: [], undone: [] }, base: null, work: { width: 2048, height: 1536 }, edge: "soft" as const, share: 0.1, state: "ready" as const, ref: { upload_id: "m" }, url: null, fromRun: false };
    const master: TrayItem = { ...base, width: 11648, height: 8736, mask, master: { bytes: 610_000_000, bits: 16, profile: null } };
    const plain: TrayItem = { ...base, width: 11648, height: 8736, mask };
    expect(localEditFor([master], LIMITS)).toEqual({ base: 1, grow: 91, feather: 137 }); // 11648 / 128 and 11648 / 85: both well inside 728
    expect(localEditFor([plain], LIMITS)).toEqual({ base: 1, grow: 64, feather: 64 }); // the same picture as an ordinary one is held to 64
  });

  // Reuse on a run that was a local edit puts the marked region back on its picture, with the edge it had. The edge is read back from the run's grow and feather, by the limits of the
  // picture it goes onto: a master's are wider. Without this, the two wider edges of a hundred-megapixel TIFF look the same (both held to 64) and Reuse would pick the wrong one.
  it("reads a past run's edge with the limits the picture has, so a TIFF's wide edges are told apart", () => {
    const master = { width: 11648, height: 8736, master: { bytes: 610_000_000, bits: 16, profile: null } };
    const plain = { width: 11648, height: 8736 };
    const soft = { grow: 91, feather: 137 }; // what Soft makes on 11648 pixels
    const veryLarge = { grow: 182, feather: 364 }; // and Very soft: 11648 / 64 and 11648 / 32
    expect(edgeOfRun(soft, master, LIMITS)).toBe("soft");
    expect(edgeOfRun(veryLarge, master, LIMITS)).toBe("very-soft");
    expect(edgeOfRun({ grow: 23, feather: 0 }, master, LIMITS)).toBe("hard");
    // the same numbers on an ordinary picture are held to 64 and 64, where Soft and Very soft are one edge: the first of them wins, so Very soft is read back as Soft
    expect(edgeOfRun(veryLarge, plain, LIMITS)).toBe("soft");
    // and a picture the server's limits do not widen (an old server, no divisor) is read by the ordinary ones even when it is a master
    expect(edgeOfRun(veryLarge, master, { grow: LIMITS.grow, feather: LIMITS.feather })).toBe("soft");
  });
});

describe("the words about a TIFF", () => {
  it("says what a tile is: a TIFF kept as it is, how deep, how big, and the profile when it is known", () => {
    expect(masterWords({ width: 11648, height: 8736, master: { bytes: 610_000_000, bits: 16, profile: "Adobe RGB (1998)" } })).toBe("TIFF, kept as it is, 16-bit, 102 MP, Adobe RGB (1998)");
    expect(masterWords({ width: 3000, height: 2000, master: { bytes: null, bits: null, profile: null } })).toBe("TIFF, kept as it is, 6 MP");
    expect(masterWords({ width: 1500, height: 1000, master: null })).toBeNull();
    expect(megapixelsText(1500, 1000)).toBe("1.5 MP");
    expect(megapixelsText(11648, 8736)).toBe("102 MP");
  });

  it("knows a TIFF by its type or its name, since some systems give a .tif no type", () => {
    expect(isTiffFile({ name: "x.tif", type: "" })).toBe(true);
    expect(isTiffFile({ name: "X.TIFF", type: "" })).toBe(true);
    expect(isTiffFile({ name: "photo", type: "image/tiff" })).toBe(true);
    expect(isTiffFile({ name: "photo.png", type: "image/png" })).toBe(false);
    expect(isTiffFile({ name: "tiff.png", type: "image/png" })).toBe(false);
  });

  it("offers Download TIFF with its size only for a picture that has one", () => {
    expect(masterDownload(makeImage(0))).toBeNull();
    expect(previewDownloadTitle(makeImage(0))).toBeUndefined();
    const image = makeImage(0, { master: { bytes: 612_400_000, url: "/api/images/image0/tiff", download_url: "/api/images/image0/tiff?download=1" } });
    expect(masterDownload(image)).toMatchObject({ label: "Download TIFF", href: "/api/images/image0/tiff?download=1" });
    expect(masterDownload(image)?.title).toContain("612.4 MB");
    expect(previewDownloadTitle(image)).toContain("preview");
    expect(masterSize(1_250_000_000)).toBe("1.25 GB");
  });
});

// ------------------------------------------------------------------ the tray: letting a TIFF in
const uploads: Array<{ finish: (result: Record<string, unknown>) => void }> = [];
vi.mock("./api", async (original) => ({
  ...(await original<typeof import("./api")>()),
  uploadImage: vi.fn(() => {
    let finish!: (result: Record<string, unknown>) => void;
    const promise = new Promise((resolve) => { finish = resolve; });
    uploads.push({ finish });
    return { promise, abort: vi.fn() };
  }),
}));

beforeEach(() => {
  uploads.length = 0;
  vi.mocked(uploadImage).mockClear();
  URL.createObjectURL = vi.fn(() => "blob:preview");
  URL.revokeObjectURL = vi.fn();
});

const file = (name: string, type: string, megabytes: number) => {
  const made = new File(["x"], name, { type });
  Object.defineProperty(made, "size", { value: megabytes * 1024 * 1024 });
  return made;
};
const flush = () => act(async () => { await Promise.resolve(); await Promise.resolve(); });

describe("adding a TIFF to the tray", () => {
  it("judges a TIFF by the TIFF limit and an ordinary picture by the ordinary one", () => {
    const { result: tray } = renderHook(() => useTray(CAPS)); // upload limit 20 MB, TIFF limit 1500 MB
    let outcome!: ReturnType<typeof tray.current.addFiles>;
    act(() => { outcome = tray.current.addFiles([file("hasselblad.tif", "image/tiff", 610), file("photo.png", "image/png", 610)], true); });
    expect(outcome.added).toBe(1);
    expect(outcome.problems).toEqual(["photo.png: the file is larger than 20 MB."]);
    act(() => { outcome = tray.current.addFiles([file("too-big.tif", "", 1600)], true); });
    expect(outcome.added).toBe(0);
    expect(outcome.problems[0]).toContain("larger than 1500 MB");
    expect(outcome.problems[0]).toContain("TIFF");
  });

  it("uses the limit the server states", () => {
    const caps: Capabilities = { ...CAPS, limits: { ...CAPS.limits, master: { max_mb: 100, max_mp: 50 } } };
    const { result: tray } = renderHook(() => useTray(caps));
    let outcome!: ReturnType<typeof tray.current.addFiles>;
    act(() => { outcome = tray.current.addFiles([file("a.tiff", "image/tiff", 150)], true); });
    expect(outcome.problems[0]).toContain("larger than 100 MB");
  });

  it("makes no preview of a TIFF while it goes up (a browser cannot show one) and keeps the server's facts when it is there", async () => {
    const { result: tray } = renderHook(() => useTray(CAPS));
    act(() => { tray.current.addFiles([file("hasselblad.tif", "image/tiff", 610)], true); });
    expect(URL.createObjectURL).not.toHaveBeenCalled();
    expect(tray.current.items[0]).toMatchObject({ state: "uploading", previewUrl: null });
    act(() => uploads[0].finish({ upload_id: "up1", url: "/u/up1", thumb_url: "/t/up1", width: 11648, height: 8736, has_alpha: false, bytes: 2048, master: { bytes: 610_000_000, bits: 16, megapixels: 101.8, profile: "Adobe RGB (1998)", has_profile: true } }));
    await flush();
    expect(tray.current.items[0]).toMatchObject({ state: "ready", width: 11648, height: 8736, master: { bytes: 610_000_000, bits: 16, profile: "Adobe RGB (1998)" } });
    expect(masterItem(tray.current.items)?.key).toBe(tray.current.items[0].key);
  });

  it("still makes a preview of an ordinary picture, which has no master", async () => {
    const { result: tray } = renderHook(() => useTray(CAPS));
    act(() => { tray.current.addFiles([file("photo.png", "image/png", 1)], true); });
    expect(URL.createObjectURL).toHaveBeenCalledTimes(1);
    act(() => uploads[0].finish({ upload_id: "up2", url: "/u/up2", thumb_url: "/t/up2", width: 100, height: 80, has_alpha: false, bytes: 10 }));
    await flush();
    expect(tray.current.items[0].master).toBeNull();
  });

  it("keeps the master label of a picture the server already has (Edit this on a result)", () => {
    const { result: tray } = renderHook(() => useTray(CAPS));
    act(() => { tray.current.addKnown([{ imageId: "r1", name: "r1", thumbUrl: "/t", url: "/u", width: 11648, height: 8736, hasAlpha: false, master: { bytes: 610_000_000, bits: null, profile: null } }]); });
    expect(tray.current.items[0].master).toEqual({ bytes: 610_000_000, bits: null, profile: null });
  });

  it("carries a result's master to the tray through the viewer", () => {
    const image = makeImage(0, { master: { bytes: 1, url: "/m", download_url: "/m?download=1" } });
    const run = makeRun({ images: [image] });
    const item = viewerItems(run).find((entry) => entry.kind === "result")!;
    expect(viewerKnown(run, item).master).toEqual({ bytes: 1, bits: null, profile: null });
    const plain = makeRun({ images: [makeImage(0)] });
    expect(viewerKnown(plain, viewerItems(plain).find((entry) => entry.kind === "result")!).master).toBeNull();
  });

  // "Edit this" on a SOURCE picture of an edit (the viewer pages through the sources too) must carry its master as well, or a TIFF that went in would come back to the tray as an
  // ordinary picture: no badge, a 1024 mask and the ordinary edge limits, and the edit would be refused or made on the preview.
  it("carries a source's master to the tray too, and nothing for an ordinary source", () => {
    const source = (master?: { bytes: number; download_url: string }) => ({
      position: 1, role: "reference" as const, id: "in1", width: 600, height: 400, has_alpha: false, url: "/api/images/in1", thumb_url: "/api/images/in1/thumb", can_4k: false,
      four_k_size: null, can_enlarge: false, enlarge_size: null, four_k: null, ...(master ? { master: { ...master, url: "/api/images/in1/tiff" } } : {}),
    });
    const run = makeRun({ mode: "edit", prompt: "tidy it", inputs: [source({ bytes: 5, download_url: "/api/images/in1/tiff?download=1" })] });
    const item = viewerItems(run).find((entry) => entry.kind === "source")!;
    expect(viewerKnown(run, item).master).toEqual({ bytes: 5, bits: null, profile: null });
    const ordinary = makeRun({ mode: "edit", prompt: "tidy it", inputs: [source()] });
    expect(viewerKnown(ordinary, viewerItems(ordinary).find((entry) => entry.kind === "source")!).master).toBeNull();
  });
});

// ------------------------------------------------------------------ the tray and the editor, as drawn
const tile = (over: Partial<TrayItem> = {}): TrayItem => ({
  key: "k1", name: "hasselblad.tif", state: "ready", progress: 1, ref: { upload_id: "u1" }, thumbUrl: "/t/u1", previewUrl: null, width: 11648, height: 8736, hasAlpha: false, missing: false, ...over,
});
const noop = () => undefined;
function drawTray(items: TrayItem[]) {
  return render(
    <Tray items={items} cap={8} notes={[]} announcement="" showShape={false} followed={1} heavy={null} onAdd={noop} onRemove={noop} onMoveBy={noop} onMoveTo={noop} onInsert={noop}
      onShape={noop} onMissing={noop} onDismissNote={noop} onMark={noop} onUnmark={noop} />,
  );
}

describe("the tray with a TIFF in it", () => {
  it("marks the tile as a TIFF kept as it is, and says what that means for an edit", () => {
    drawTray([tile({ master: { bytes: 610_000_000, bits: 16, profile: "Adobe RGB (1998)" } })]);
    const badge = document.querySelector('[data-master="true"]') as HTMLElement;
    expect(badge.textContent).toContain("TIFF");
    expect(badge.title).toBe("TIFF, kept as it is, 16-bit, 102 MP, Adobe RGB (1998)");
    const note = document.querySelector('[data-note="master"]') as HTMLElement;
    expect(note.textContent).toContain("kept exactly as it is");
    expect(note.textContent).toContain("no colour conversion");
    expect(note.textContent).toContain("Without a marked part");
  });

  it("says the result will be a TIFF when the TIFF has the marked part", () => {
    const mask = { history: { ops: [], undone: [] }, base: null, work: { width: 2048, height: 1536 }, edge: "soft" as const, share: 0.1, state: "ready" as const, ref: { upload_id: "m" }, url: null, fromRun: false };
    drawTray([tile({ master: { bytes: 1, bits: 16, profile: null }, mask })]);
    expect((document.querySelector('[data-note="master"]') as HTMLElement).textContent).toContain("The result will be a TIFF too");
  });

  it("shows nothing about TIFFs for an ordinary picture", () => {
    drawTray([tile({ name: "photo.png", width: 1000, height: 800 })]);
    expect(document.querySelector('[data-master="true"]')).toBeNull();
    expect(document.querySelector('[data-note="master"]')).toBeNull();
  });
});

describe("the mask editor opened from the tray", () => {
  // The editor tests below give the editor its `master` flag directly. This one holds the WIRING: the tray must tell the editor the picture it opens is a TIFF master, or the person
  // marks a hundred-megapixel picture on a 1024-pixel region and is told nothing about the TIFF.
  const opened = () => screen.getByTestId("mask-canvas") as HTMLCanvasElement;

  it("is made at 2048 pixels for a TIFF master, with the note about it", () => {
    drawTray([tile({ master: { bytes: 610_000_000, bits: 16, profile: null } })]);
    fireEvent.click(document.querySelector('[data-action="mark"]') as HTMLElement);
    expect([opened().width, opened().height]).toEqual([2048, 1536]);
    expect(document.querySelectorAll('[data-note="master"]').length).toBeGreaterThan(1); // the tray's note, and the editor's
  });

  it("is made at 1024 pixels for an ordinary picture, with no note", () => {
    drawTray([tile({ name: "photo.png", width: 4000, height: 3000 })]);
    fireEvent.click(document.querySelector('[data-action="mark"]') as HTMLElement);
    expect([opened().width, opened().height]).toEqual([1024, 768]);
    expect(document.querySelector('[data-note="master"]')).toBeNull();
  });
});

describe("the mask editor on a TIFF", () => {
  const editor = (master: boolean) => render(
    <MaskEditor open label="Image 1: x" pictureUrl="/i/x" width={4000} height={3000} initial={null} master={master} onDone={noop} onCancel={noop}
      encode={async () => new Blob(["png"])} loadRegion={async () => new Uint8Array()} />,
  );

  it("makes the region at 2048 pixels for a master and at 1024 for an ordinary picture, and tells the person which it is", () => {
    editor(true);
    const master = screen.getByTestId("mask-canvas") as HTMLCanvasElement;
    expect([master.width, master.height]).toEqual([2048, 1536]);
    expect(document.querySelector('[data-note="master"]')?.textContent).toContain("TIFF kept as it is");
    cleanup();
    editor(false);
    const plain = screen.getByTestId("mask-canvas") as HTMLCanvasElement;
    expect([plain.width, plain.height]).toEqual([1024, 768]);
    expect(document.querySelector('[data-note="master"]')).toBeNull();
  });
});

describe("the viewer with a TIFF", () => {
  const props = (run: ReturnType<typeof makeRun>) => ({
    run, index: 0, notice: null, canEdit: false, readOnly: false, making4k: new Set<string>(), enlarging: new Set<string>(), enlargeWaiting: new Set<string>(), upscaler: null,
    onIndex: noop, onRegenerateLarger: noop, onMake4K: noop, onEnlarge: noop, onEditThis: () => true, onDeletePicture: noop, onClose: noop,
  });

  it("offers Download TIFF beside a Download that now says it is the preview", () => {
    const image = makeImage(0, { master: { bytes: 612_400_000, url: "/api/images/image0/tiff", download_url: "/api/images/image0/tiff?download=1" } });
    render(<Lightbox {...props(makeRun({ images: [image] }))} />);
    const tiff = document.querySelector('[data-action="download-tiff"]') as HTMLAnchorElement;
    expect(tiff.getAttribute("href")).toBe("/api/images/image0/tiff?download=1");
    expect(tiff.textContent).toContain("Download TIFF");
    expect(screen.getByText("Download preview")).toBeTruthy();
  });

  it("is as it was for a picture with no TIFF", () => {
    render(<Lightbox {...props(makeRun({ images: [makeImage(0)] }))} />);
    expect(document.querySelector('[data-action="download-tiff"]')).toBeNull();
    expect(screen.queryByText("Download preview")).toBeNull();
    expect(screen.getByText("Download")).toBeTruthy();
  });
});
