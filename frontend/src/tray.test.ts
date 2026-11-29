import { describe, expect, it } from "vitest";
import {
  addItems,
  editCost,
  followedPosition,
  inputRefs,
  insertReference,
  moveBy,
  moveItem,
  positionOf,
  removeItem,
  room,
  shapeFromForRequest,
  submitBlock,
  type TrayItem,
} from "./tray";

function item(key: string, over: Partial<TrayItem> = {}): TrayItem {
  return {
    key, name: `${key}.png`, state: "ready", progress: 1, ref: { upload_id: `up-${key}` }, thumbUrl: `/t/${key}`,
    previewUrl: null, width: 100, height: 80, hasAlpha: false, missing: false, ...over,
  };
}
const keys = (items: readonly TrayItem[]) => items.map((i) => i.key).join("");
const tray = (letters: string) => [...letters].map((k) => item(k));

describe("the cap", () => {
  it("room is what is left, never negative", () => {
    expect(room(tray("ab"), 4)).toBe(2);
    expect(room(tray("abcd"), 4)).toBe(0);
    expect(room(tray("abcdef"), 4)).toBe(0);
  });

  it("adding keeps the first images that fit and counts the rest as skipped", () => {
    const result = addItems(tray("ab"), tray("cdefg"), 4);
    expect(keys(result.items)).toBe("abcd");
    expect(result.skipped).toBe(3);
  });

  it("adding to a full tray adds nothing, and nothing is skipped silently", () => {
    const result = addItems(tray("abcd"), tray("e"), 4);
    expect(keys(result.items)).toBe("abcd");
    expect(result.skipped).toBe(1);
  });

  it("adding within the cap skips nothing", () => {
    expect(addItems(tray("a"), tray("bc"), 4)).toMatchObject({ skipped: 0 });
  });

  it("adding never changes the lists it was given", () => {
    const first = tray("ab");
    addItems(first, tray("c"), 4);
    expect(keys(first)).toBe("ab");
  });
});

describe("order", () => {
  it("removing keeps the others in order, and a missing key changes nothing", () => {
    expect(keys(removeItem(tray("abc"), "b"))).toBe("ac");
    expect(keys(removeItem(tray("abc"), "z"))).toBe("abc");
  });

  it("moving puts the item at a place and shifts the rest", () => {
    expect(keys(moveItem(tray("abcd"), "d", 0))).toBe("dabc");
    expect(keys(moveItem(tray("abcd"), "a", 2))).toBe("bcad");
    expect(keys(moveItem(tray("abcd"), "b", 1))).toBe("abcd");
  });

  it("moving clamps to the ends and ignores a key that isn't there", () => {
    expect(keys(moveItem(tray("abc"), "a", 99))).toBe("bca");
    expect(keys(moveItem(tray("abc"), "c", -5))).toBe("cab");
    expect(keys(moveItem(tray("abc"), "z", 0))).toBe("abc");
  });

  it("Move earlier and Move later step by one and stop at the ends", () => {
    expect(keys(moveBy(tray("abc"), "b", -1))).toBe("bac");
    expect(keys(moveBy(tray("abc"), "b", 1))).toBe("acb");
    expect(keys(moveBy(tray("abc"), "a", -1))).toBe("abc");
    expect(keys(moveBy(tray("abc"), "c", 1))).toBe("abc");
    expect(keys(moveBy(tray("abc"), "z", 1))).toBe("abc");
  });

  it("positions count from 1, which is what 'image 1' means", () => {
    const items = tray("abc");
    expect([positionOf(items, "a"), positionOf(items, "c"), positionOf(items, "z")]).toEqual([1, 3, 0]);
  });

  it("the references sent are the ready images in the order shown", () => {
    const items = moveItem(tray("abc"), "c", 0);
    expect(inputRefs(items)).toEqual([{ upload_id: "up-c" }, { upload_id: "up-a" }, { upload_id: "up-b" }]);
  });

  it("images still uploading, or with no reference, are not sent", () => {
    const items = [item("a"), item("b", { state: "uploading", ref: null }), item("c", { ref: null })];
    expect(inputRefs(items)).toEqual([{ upload_id: "up-a" }]);
  });

  it("an image from an earlier run is sent by its id", () => {
    expect(inputRefs([item("a", { ref: { image_id: "img1" } })])).toEqual([{ image_id: "img1" }]);
  });
});

describe("what blocks Generate", () => {
  it("an empty tray", () => {
    expect(submitBlock([])).toBe("Add at least one image to edit.");
  });

  it("uploads that are still going, singular and plural", () => {
    expect(submitBlock([item("a"), item("b", { state: "uploading" })])).toBe("Waiting for 1 upload to finish.");
    expect(submitBlock([item("a", { state: "uploading" }), item("b", { state: "uploading" })])).toBe("Waiting for 2 uploads to finish.");
  });

  it("an image whose file is gone, named by its place", () => {
    expect(submitBlock([item("a"), item("b", { missing: true })])).toBe("Image 2 is no longer available. Remove it or add it again.");
  });

  it("uploading is reported before a missing image", () => {
    expect(submitBlock([item("a", { missing: true }), item("b", { state: "uploading" })])).toContain("Waiting for 1 upload");
  });

  it("nothing, when every image is ready", () => {
    expect(submitBlock(tray("ab"))).toBeNull();
  });
});

describe("the result's shape (decision #30)", () => {
  it("follows the last image unless one was chosen", () => {
    expect(followedPosition(tray("abc"), null)).toBe(3);
    expect(followedPosition(tray("abc"), "a")).toBe(1);
  });

  it("a chosen image is followed by identity, so reordering does not change which one", () => {
    const items = moveItem(tray("abc"), "a", 2);
    expect(followedPosition(items, "a")).toBe(3); // 'a' is now last, and still the one chosen
    expect(followedPosition(moveItem(tray("abc"), "c", 0), "a")).toBe(2);
  });

  it("a chosen image that was removed falls back to the last", () => {
    expect(followedPosition(tray("ab"), "z")).toBe(2);
  });

  it("an empty tray follows nothing", () => {
    expect(followedPosition([], null)).toBe(0);
  });

  it("shape_from is sent only for an image other than the default", () => {
    expect(shapeFromForRequest(tray("abc"), null)).toBeNull();
    expect(shapeFromForRequest(tray("abc"), "a")).toBe(1);
    expect(shapeFromForRequest(tray("abc"), "b")).toBe(2);
    expect(shapeFromForRequest(tray("abc"), "c")).toBeNull(); // the last is what the pipeline does anyway
    expect(shapeFromForRequest(tray("abc"), "z")).toBeNull();
  });
});

describe("inserting 'image N' into the prompt", () => {
  it("into an empty prompt", () => {
    expect(insertReference("", 0, 0, 2)).toEqual({ text: "image 2", caret: 7 });
  });

  it("at the end of a sentence, with a space before it", () => {
    expect(insertReference("put the dog from", 16, 16, 1)).toEqual({ text: "put the dog from image 1", caret: 24 });
  });

  it("at the start, with a space after it", () => {
    expect(insertReference("into the scene", 0, 0, 3)).toEqual({ text: "image 3 into the scene", caret: 8 });
  });

  it("in the middle of a word, with a space either side", () => {
    expect(insertReference("abcd", 2, 2, 1)).toEqual({ text: "ab image 1 cd", caret: 11 });
  });

  it("replaces the selected text", () => {
    expect(insertReference("put it in THAT place", 10, 14, 2)).toEqual({ text: "put it in image 2 place", caret: 17 });
  });

  it("an end before the start is the same selection", () => {
    expect(insertReference("put it in THAT place", 14, 10, 2)).toEqual(insertReference("put it in THAT place", 10, 14, 2));
  });

  it("adds no space after whitespace, an opening bracket or a quote", () => {
    expect(insertReference("a ", 2, 2, 1)?.text).toBe("a image 1");
    expect(insertReference("a\n", 2, 2, 1)?.text).toBe("a\nimage 1");
    expect(insertReference("(", 1, 1, 1)?.text).toBe("(image 1");
    expect(insertReference('say "', 5, 5, 1)?.text).toBe('say "image 1');
  });

  it("adds no space before punctuation or whitespace that follows", () => {
    expect(insertReference("a ,b", 2, 2, 1)?.text).toBe("a image 1,b");
    expect(insertReference("a.", 1, 1, 1)?.text).toBe("a image 1.");
    expect(insertReference("a )", 2, 2, 1)?.text).toBe("a image 1)");
    expect(insertReference("a b", 2, 2, 1)?.text).toBe("a image 1 b"); // a word follows: a space is added after
  });

  it("puts the caret right after the token when a space already follows", () => {
    const result = insertReference("hello world", 5, 5, 1)!;
    expect(result.text).toBe("hello image 1 world");
    expect(result.text.slice(0, result.caret)).toBe("hello image 1");
  });

  it("puts the caret after a space it had to add, ready for the next word", () => {
    const result = insertReference("helloworld", 5, 5, 1)!;
    expect(result.text).toBe("hello image 1 world");
    expect(result.text.slice(0, result.caret)).toBe("hello image 1 ");
  });

  it("clamps an out-of-range caret", () => {
    expect(insertReference("abc", 99, 99, 1)?.text).toBe("abc image 1");
    expect(insertReference("abc", -4, -4, 1)?.text).toBe("image 1 abc");
  });

  it("refuses to make the prompt longer than its limit", () => {
    expect(insertReference("abc", 3, 3, 1, 8)).toBeNull(); // "abc image 1" is 11
    expect(insertReference("abc", 3, 3, 1, 11)?.text).toBe("abc image 1");
  });
});

describe("the cost hint", () => {
  it("is images × (resolution ÷ 1024)²", () => {
    expect(editCost(1, 1024, 8).units).toBe(1);
    expect(editCost(2, 1024, 8).units).toBe(2);
    expect(editCost(1, 2048, 8).units).toBe(4);
    expect(editCost(4, 2048, 8).units).toBe(16);
  });

  it("is worded in units, singular for one", () => {
    expect(editCost(1, 1024, 8).label).toBe("1 unit");
    expect(editCost(3, 1024, 8).label).toBe("3 units");
    expect(editCost(4, 2048, 8).label).toBe("16 units");
  });

  it("warns only above the threshold, not at it", () => {
    expect(editCost(2, 2048, 8).heavy).toBe(false); // 8 units: at the threshold
    expect(editCost(3, 2048, 8).heavy).toBe(true); // 12
    expect(editCost(4, 1024, 8).heavy).toBe(false);
  });

  it("never warns when the threshold is 0", () => {
    expect(editCost(10, 2048, 0).heavy).toBe(false);
  });

  it("an empty tray costs nothing", () => {
    expect(editCost(0, 2048, 8)).toMatchObject({ units: 0, heavy: false });
  });
});

// ------------------------------------------------------------------ a region marked on a picture, for a local edit (DESIGN.md §48.5, criteria 521 to 526)
import { localEditFor, maskCount, maskWords, maskedItem, type TrayMask } from "./tray";

const LIMITS = { grow: { min: 0, max: 64, default: 8 }, feather: { min: 0, max: 64, default: 12 } };
const region = (over: Partial<TrayMask> = {}): TrayMask => ({
  history: { ops: [], undone: [] }, base: null, work: { width: 100, height: 80 }, edge: "soft", share: 0.25, state: "ready", ref: { upload_id: "up-mask" }, url: "blob:mask", fromRun: false, ...over,
});

describe("a region on a picture", () => {
  it("is found on the one picture that has it and counts as one image", () => {
    const items = [item("a"), item("b", { mask: region() }), item("c")];
    expect(maskedItem(items)?.key).toBe("b");
    expect(maskCount(items)).toBe(1);
    expect(maskedItem(tray("abc"))).toBeUndefined();
    expect(maskCount(tray("abc"))).toBe(0);
  });

  it("is sent last, with the role mask, after every picture, whatever picture it was marked on", () => {
    const items = [item("a", { mask: region() }), item("b")];
    expect(inputRefs(items)).toEqual([{ upload_id: "up-a" }, { upload_id: "up-b" }, { upload_id: "up-mask", role: "mask" }]);
    expect(inputRefs(tray("ab"))).toEqual([{ upload_id: "up-a" }, { upload_id: "up-b" }]); // no region: as it always was
  });

  it("is not sent while it is still going up", () => {
    expect(inputRefs([item("a", { mask: region({ state: "uploading", ref: null }) })])).toEqual([{ upload_id: "up-a" }]);
  });

  it("takes a place from the cap, in what can still be added and in what can be sent", () => {
    expect(room(tray("ab"), 4)).toBe(2);
    expect(room([item("a", { mask: region() }), item("b")], 4)).toBe(1);
    expect(room([...tray("abc"), item("d", { mask: region() })], 4)).toBe(0);
    expect(submitBlock([...tray("abc"), item("d", { mask: region() })], 4)).toMatch(/at most 4 images and the mask counts as one/);
    expect(submitBlock([...tray("abc"), item("d")], 4)).toBeNull(); // four pictures and no region fit
    expect(submitBlock([...tray("ab"), item("c", { mask: region() })], 4)).toBeNull();
    expect(submitBlock([...tray("abcd")], undefined)).toBeNull(); // the cap is checked when it is given
  });

  it("holds Generate while it goes up, and says so", () => {
    expect(submitBlock([item("a", { mask: region({ state: "uploading", ref: null }) })], 4)).toBe("Waiting for the mask to finish uploading.");
    expect(submitBlock([item("a", { mask: region() })], 4)).toBeNull();
  });

  it("makes the option of the request from the picture it was marked on: its place and the edge for its size", () => {
    const items = [item("a"), item("b", { width: 2752, height: 1536, mask: region({ edge: "soft" }) })];
    expect(localEditFor(items, LIMITS)).toEqual({ base: 2, grow: 22, feather: 32 }) // 2752 / 128 = 21.5, 2752 / 85 = 32.4;
    expect(localEditFor([item("a", { width: 1024, height: 768, mask: region({ edge: "hard" }) })], LIMITS)).toEqual({ base: 1, grow: 2, feather: 0 });
  });

  it("has no option when nothing is marked, the limits are not known, or the picture's size is not known yet", () => {
    expect(localEditFor(tray("ab"), LIMITS)).toBeNull();
    expect(localEditFor([item("a", { mask: region() })], undefined)).toBeNull();
    expect(localEditFor([item("a", { width: null, height: null, mask: region() })], LIMITS)).toBeNull();
  });

  it("is told in words, with how much is marked when that is known", () => {
    expect(maskWords(null)).toBeNull();
    expect(maskWords(region({ share: 0.256 }))).toBe("region marked (26%)");
    expect(maskWords(region({ share: 0.004 }))).toBe("region marked (under 1%)");
    expect(maskWords(region({ share: null }))).toBe("region marked");
    expect(maskWords(region({ state: "uploading", share: 0.5 }))).toBe("region marked (50%), uploading");
  });
});
