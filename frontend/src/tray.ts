// The reference tray of Edit mode (DESIGN.md §21.4): the images that go to the model with the prompt, in the
// order it will see them. Everything here is a pure function of the list, so the rules (the cap, the order, what
// blocks Generate, what "image N" in the prompt refers to) can be tested without a browser.

import { edgeLimitsFor, edgeOf, localEditOption, type Edge, type EdgeLimits, type History } from "./maskedit";
import type { InputRef } from "./types";

/** The region marked on one picture of the tray, for a local edit (DESIGN.md §48.5). It is a picture of its own that goes with the edit as its mask (role `mask`, the last of the images),
 *  and it is made once, in the editor, and sent ahead like any picture so that Generate is quick. */
export interface TrayMask {
  history: History; // what was marked in the editor, so that it can be opened again with Undo; empty for a region that came from an earlier run
  base: Uint8Array | null; // a region that was already there and the marks are drawn over (an earlier run's mask, once the editor has read it), at `work` size
  work: { width: number; height: number }; // the size `base` and the file are at
  edge: Edge; // how soft the edge of the change is (Hard, Soft, Very soft)
  share: number | null; // how much of the picture is marked, 0 to 1, for the tile's words (null for a region taken from an earlier run, before the editor has read it)
  state: "uploading" | "ready";
  ref: InputRef | null; // how the server is told about the mask picture: its staged upload, or (after the run was queued) the server's copy; set once ready
  url: string | null; // the mask as a picture to look at: a local one while it goes up, the server's after
  fromRun: boolean; // true while the region has only been taken from an earlier run's mask and not yet read into `base`
}

/** What the tray knows about a picture's TIFF master (DESIGN.md §49.4): the file is kept as it is. The numbers are null for a picture that was not just uploaded (the server tells the page of a
 *  master's size, not of its colour depth). */
export interface MasterLabel {
  bytes: number | null;
  bits: number | null;
  profile: string | null;
}

export interface TrayItem {
  key: string; // a stable id for this page only: reordering changes positions, never keys
  name: string; // the file's name, for labels
  state: "uploading" | "ready";
  progress: number; // 0..1 while uploading
  ref: InputRef | null; // how the server is told about it; set once it is ready
  thumbUrl: string | null; // the server's thumbnail, once ready
  fullUrl?: string | null; // the whole picture, once the server has it (the mask editor marks on it); the thumbnail is used where it is not known
  previewUrl: string | null; // a local preview while the upload is under way
  width: number | null;
  height: number | null;
  hasAlpha: boolean;
  missing: boolean; // its picture could not be loaded, so the file is probably gone
  mask?: TrayMask | null; // the region marked on it for a local edit (at most one picture of the tray has one)
  master?: MasterLabel | null; // set for a picture that is a TIFF kept as it is: the region is marked on its preview and put into a copy of the file (DESIGN.md §49)
}

/** An image the server already has (an earlier result or input) that can go straight into the tray. */
export interface KnownImage {
  imageId: string;
  name: string;
  thumbUrl: string | null;
  url?: string | null; // the whole picture, where it is known
  width: number;
  height: number;
  hasAlpha: boolean;
  master?: MasterLabel | null;
}

/** How many more images fit. */
export function room(items: readonly TrayItem[], cap: number): number {
  return Math.max(0, cap - items.length - maskCount(items)); // a local edit's mask is an image too
}

/** Add `added` after the existing items, keeping the first ones that fit; `skipped` is how many did not. */
export function addItems(items: readonly TrayItem[], added: readonly TrayItem[], cap: number): { items: TrayItem[]; skipped: number } {
  const fit = Math.min(room(items, cap), added.length);
  return { items: [...items, ...added.slice(0, fit)], skipped: added.length - fit };
}

export function removeItem(items: readonly TrayItem[], key: string): TrayItem[] {
  return items.filter((item) => item.key !== key);
}

/** Put the item at `toIndex` (0-based, clamped), shifting the others. A key that isn't there changes nothing. */
export function moveItem(items: readonly TrayItem[], key: string, toIndex: number): TrayItem[] {
  const from = items.findIndex((item) => item.key === key);
  if (from < 0) return [...items];
  const to = Math.max(0, Math.min(items.length - 1, toIndex));
  const next = [...items];
  const [moved] = next.splice(from, 1);
  next.splice(to, 0, moved);
  return next;
}

export function moveBy(items: readonly TrayItem[], key: string, delta: number): TrayItem[] {
  const from = items.findIndex((item) => item.key === key);
  return from < 0 ? [...items] : moveItem(items, key, from + delta);
}

/** The 1-based place the model will see this item at (what "image N" means), or 0 if it isn't in the tray. */
export function positionOf(items: readonly TrayItem[], key: string): number {
  return items.findIndex((item) => item.key === key) + 1;
}

/** What the mask editor hands back when it is done: the marks (so they can be opened again), the region as a PNG file, and the edge that was chosen. */
export interface MaskResult {
  history: History;
  base: Uint8Array | null;
  work: { width: number; height: number };
  edge: Edge;
  share: number;
  blob: Blob;
}

/** The picture of the tray that has a region marked on it, if one has (a local edit has exactly one). */
export function maskedItem(items: readonly TrayItem[]): TrayItem | undefined {
  return items.find((item) => !!item.mask);
}

/** How many images a local edit's mask adds to what is sent: 0 or 1. It counts towards the most an edit takes (the server counts every image, DESIGN.md §48.4). */
export function maskCount(items: readonly TrayItem[]): number {
  return maskedItem(items) ? 1 : 0;
}

/** Why Generate must wait, or null when the tray can be sent. `cap` is the most images one edit takes; given, it is also checked with the mask counted in. */
export function submitBlock(items: readonly TrayItem[], cap?: number): string | null {
  if (items.length === 0) return "Add at least one image to edit.";
  const uploading = items.filter((item) => item.state === "uploading").length;
  if (uploading) return uploading === 1 ? "Waiting for 1 upload to finish." : `Waiting for ${uploading} uploads to finish.`;
  const missing = items.findIndex((item) => item.missing);
  if (missing >= 0) return `Image ${missing + 1} is no longer available. Remove it or add it again.`;
  const masked = maskedItem(items);
  if (masked?.mask?.state === "uploading") return "Waiting for the mask to finish uploading.";
  if (masked && cap !== undefined && items.length + 1 > cap) return `One edit takes at most ${cap} images and the mask counts as one: remove a picture, or take the marked region off.`;
  return null;
}

/** What the server is sent: every ready image, in order, and then the mask of a local edit (role `mask`), which is always last so that it can never be taken for a picture to edit or set the
 *  result's shape. */
export function inputRefs(items: readonly TrayItem[]): InputRef[] {
  const pictures = items.flatMap((item) => (item.state === "ready" && item.ref ? [item.ref] : []));
  const mask = maskedItem(items)?.mask;
  return mask && mask.state === "ready" && mask.ref ? [...pictures, { ...mask.ref, role: "mask" as const }] : pictures;
}

/** The `local_edit` option for the request (the picture that was marked, 1-based, and the edge worked out for its size), or null when nothing is marked or the picture's size is not known yet. */
export function localEditFor(items: readonly TrayItem[], limits: EdgeLimits | undefined): { base: number; grow: number; feather: number } | null {
  const item = maskedItem(items);
  if (!item?.mask || !limits || !item.width || !item.height) return null;
  return localEditOption(positionOf(items, item.key), item.mask.edge, item.width, item.height, edgeLimitsFor(limits, item.width, item.height, !!item.master));
}

/** The first picture of the tray that is a TIFF master, if there is one. */
export function masterItem(items: readonly TrayItem[]): TrayItem | undefined {
  return items.find((item) => !!item.master);
}

/** "12 MP" or "101 MP": a picture's size in megapixels, for a tile's words. */
export function megapixelsText(width: number, height: number): string {
  const mp = (width * height) / 1_000_000;
  return `${mp >= 10 ? Math.round(mp) : Math.round(mp * 10) / 10} MP`;
}

/** What a tile says about a TIFF kept as it is, for its tooltip and a screen reader: null for a picture that is not one. */
export function masterWords(item: Pick<TrayItem, "master" | "width" | "height">): string | null {
  const master = item.master;
  if (!master) return null;
  const parts = ["TIFF, kept as it is"];
  if (master.bits) parts.push(`${master.bits}-bit`);
  if (item.width && item.height) parts.push(megapixelsText(item.width, item.height));
  if (master.profile) parts.push(master.profile);
  return parts.join(", ");
}

/** What a tile says about its region, for its label and its words: null when it has none. */
export function maskWords(mask: TrayMask | null | undefined): string | null {
  if (!mask) return null;
  const percent = mask.share === null ? null : mask.share < 0.01 ? "under 1%" : `${Math.round(mask.share * 100)}%`;
  const words = percent ? `region marked (${percent})` : "region marked";
  return mask.state === "uploading" ? `${words}, uploading` : words;
}

/** The edge a past run used, as the tray holds it, from its `local_edit` option and the picture it is being put back on (Reuse, DESIGN.md §48.6).
 *
 *  It is judged by the limits THAT picture has: a TIFF master's are wider (a sixteenth of its long side, §49.7). Judged by the ordinary ones, the Soft edge a hundred-megapixel
 *  TIFF was edited with (91 and 137 pixels) and its Very soft one (182 and 364) would both be held to 64 and could not be told apart, so Reuse would put back the wrong edge and
 *  the next run would not repeat the one it was meant to. The picture is passed whole, so the master is not a separate flag a caller can forget. */
export function edgeOfRun(option: { grow: number; feather: number }, picture: { width: number; height: number; master?: unknown }, limits: EdgeLimits): Edge {
  return edgeOf(option, picture.width, picture.height, edgeLimitsFor(limits, picture.width, picture.height, !!picture.master));
}

/** The place the result's shape follows when Size is Auto: the chosen image, or by default the last (the pipeline's
 *  own rule, DESIGN.md decision #30). 0 for an empty tray. */
export function followedPosition(items: readonly TrayItem[], shapeKey: string | null): number {
  const chosen = shapeKey ? positionOf(items, shapeKey) : 0;
  return chosen || items.length;
}

/** `shape_from` for the request: only when a different image than the default (the last) was chosen. */
export function shapeFromForRequest(items: readonly TrayItem[], shapeKey: string | null): number | null {
  const chosen = shapeKey ? positionOf(items, shapeKey) : 0;
  return chosen && chosen !== items.length ? chosen : null;
}

/** Put "image N" into the prompt at the caret, replacing any selection and adding a space where one is needed.
 *  The caret lands after what was added. Null if the result would be longer than `limit`. */
export function insertReference(text: string, start: number, end: number, n: number, limit = Infinity): { text: string; caret: number } | null {
  const from = Math.max(0, Math.min(text.length, Math.min(start, end)));
  const to = Math.max(0, Math.min(text.length, Math.max(start, end)));
  const before = text.slice(0, from);
  const after = text.slice(to);
  const lead = before && !/[\s(["'“‘]$/.test(before) ? " " : "";
  const trail = after && !/^[\s.,;:!?)\]"'”’]/.test(after) ? " " : "";
  const added = `${lead}image ${n}${trail}`;
  const next = before + added + after;
  return next.length > limit ? null : { text: next, caret: before.length + added.length };
}

/** An edit's cost in "units": one image at 1K is 1, and it grows with the number of images and the square of the
 *  resolution (every input is resized to about resolution² pixels, DESIGN.md §21.2). `heavy` once it is over the
 *  warning threshold from the server (0 = never warn). */
export function editCost(images: number, resolution: number, warnUnits: number): { units: number; label: string; heavy: boolean } {
  const units = Math.max(0, images) * (resolution / 1024) ** 2;
  return { units, label: `${units} unit${units === 1 ? "" : "s"}`, heavy: warnUnits > 0 && units > warnUnits };
}
