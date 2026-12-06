// The tray's state and its uploads (DESIGN.md §21.4). The rules about the list itself are in tray.ts; this holds the
// list, starts an upload as soon as a file is added (so Generate is quick), and tidies up after itself: an image taken
// out of the tray while it is still going up is stopped, and one that had already been staged is deleted.

import { useCallback, useEffect, useRef, useState } from "react";
import { api, uploadImage } from "./api";
import { NOT_A_PICTURE, isTiffFile, mayBePicture } from "./paste";
import type { Edge } from "./maskedit";
import { addItems, moveBy as moveByInList, moveItem, positionOf, removeItem, room, type KnownImage, type MaskResult, type TrayItem, type TrayMask } from "./tray";
import type { Capabilities, ImageRun, RunInput } from "./types";

export interface TrayNote {
  id: number;
  text: string;
}

export interface AddOutcome {
  added: number;
  skipped: number;
  keys: string[]; // the keys of the images that were added, in order
  problems: string[]; // what was refused here, each named (a file too large, a file that is not a picture, how many did not fit)
}

export function useTray(caps: Capabilities | null) {
  const cap = caps?.limits.input_images.max ?? 0;
  const uploadLimitMb = caps?.limits.upload_mb ?? 20;
  const masterLimitMb = caps?.limits.master?.max_mb ?? 1500; // a TIFF is kept as it is and has a limit of its own (DESIGN.md §49.4)
  const [items, setItems] = useState<TrayItem[]>([]);
  const [shapeKey, setShapeKey] = useState<string | null>(null);
  const [notes, setNotes] = useState<TrayNote[]>([]);
  const [announcement, setAnnouncement] = useState("");
  const latest = useRef<TrayItem[]>([]); // the list as of now, for callbacks that run later
  const aborts = useRef(new Map<string, () => void>()); // uploads under way, by item key
  const maskAborts = useRef(new Map<string, () => void>()); // mask uploads under way, by item key
  const counter = useRef(0);
  const noteId = useRef(0);

  const commit = useCallback((next: TrayItem[]) => {
    latest.current = next;
    setItems(next);
  }, []);
  const patch = useCallback((key: string, change: Partial<TrayItem>) => {
    commit(latest.current.map((item) => (item.key === key ? { ...item, ...change } : item)));
  }, [commit]);
  const note = useCallback((text: string) => setNotes((all) => [...all, { id: ++noteId.current, text }]), []);
  const dismissNote = useCallback((id: number) => setNotes((all) => all.filter((n) => n.id !== id)), []);
  const newKey = () => `tray-${++counter.current}`;

  /** Let go of a region marked on an item: stop its upload or delete the staged file nobody has claimed, and free its picture. */
  const releaseMask = useCallback((item: TrayItem) => {
    const mask = item.mask;
    if (!mask) return;
    if (mask.state === "uploading") {
      maskAborts.current.get(item.key)?.();
      maskAborts.current.delete(item.key);
    } else if (mask.ref && "upload_id" in mask.ref) void api.deleteUpload(mask.ref.upload_id).catch(() => undefined);
    if (mask.url?.startsWith("blob:")) URL.revokeObjectURL(mask.url);
  }, []);

  /** Let go of what an item holds: stop its upload, or delete the staged file nobody has claimed, and free its preview.
   *  An upload is stopped only while bytes are still going out. Once the last one has been sent the server will stage
   *  the picture whatever we do, so the answer is let through and `startUpload` deletes what lands for an item that is
   *  no longer in the tray. */
  const release = useCallback((item: TrayItem) => {
    if (!(item.state === "uploading" && item.progress >= 1)) {
      aborts.current.get(item.key)?.();
      aborts.current.delete(item.key);
    }
    if (item.previewUrl) URL.revokeObjectURL(item.previewUrl);
    if (item.state === "ready" && item.ref && "upload_id" in item.ref) void api.deleteUpload(item.ref.upload_id).catch(() => undefined);
    releaseMask(item);
  }, [releaseMask]);

  const startUpload = useCallback((key: string, file: File) => {
    const { promise, abort } = uploadImage(file, (progress) => patch(key, { progress }));
    aborts.current.set(key, abort);
    promise.then(
      (result) => {
        aborts.current.delete(key);
        const item = latest.current.find((i) => i.key === key);
        if (!item) {
          void api.deleteUpload(result.upload_id).catch(() => undefined); // it was taken out while going up
          return;
        }
        if (item.previewUrl) URL.revokeObjectURL(item.previewUrl);
        patch(key, {
          state: "ready", progress: 1, ref: { upload_id: result.upload_id }, thumbUrl: result.thumb_url ?? result.url, fullUrl: result.url,
          previewUrl: null, width: result.width, height: result.height, hasAlpha: result.has_alpha,
          master: result.master ? { bytes: result.master.bytes, bits: result.master.bits, profile: result.master.profile } : null, // a TIFF: kept as it came; its size is the file's, not the preview's
        });
      },
      (error: unknown) => {
        aborts.current.delete(key);
        if (error instanceof DOMException && error.name === "AbortError") return;
        const item = latest.current.find((i) => i.key === key);
        if (item?.previewUrl) URL.revokeObjectURL(item.previewUrl);
        commit(removeItem(latest.current, key));
        note(`${file.name || "A file"}: ${error instanceof Error ? error.message : "it could not be uploaded."}`); // rejected on its own
      },
    );
  }, [commit, note, patch]);

  /** Add files from the picker, a drop or a paste. Each is checked on its own (a file that is not a picture, a file over the size limit); the first that fit
   *  are kept. What was refused is returned as `problems` and, unless `quiet`, posted in the tray, which is where a person adding to Edit is looking. Generate
   *  asks for `quiet` because its tray is not on screen: it says the reasons itself, in a toast, or posts them once the card has become Edit (§36.2). */
  const addFiles = useCallback((files: File[], quiet = false): AddOutcome => {
    const problems: string[] = [];
    const problem = (text: string) => {
      problems.push(text);
      if (!quiet) note(text);
    };
    const usable = files.filter((file) => {
      if (!mayBePicture(file)) {
        problem(`${file.name || "A file"}: ${NOT_A_PICTURE}`);
        return false;
      }
      const tiff = isTiffFile(file); // a TIFF is kept exactly as it is, and may be much bigger than an ordinary picture
      const megabytes = tiff ? masterLimitMb : uploadLimitMb;
      if (file.size > megabytes * 1024 * 1024) {
        problem(`${file.name || "A file"}: the file is larger than ${megabytes} MB${tiff ? " (the limit for a TIFF on this server)" : ""}.`);
        return false;
      }
      return true;
    });
    const candidates = usable.map<TrayItem>((file) => ({
      key: newKey(), name: file.name || "pasted image", state: "uploading", progress: 0, ref: null, thumbUrl: null,
      previewUrl: file.type.startsWith("image/") && !isTiffFile(file) ? URL.createObjectURL(file) : null, // (a browser cannot show a TIFF: the tile waits for the server's preview)
      width: null, height: null, hasAlpha: false, missing: false,
    }));
    const { items: next, skipped } = addItems(latest.current, candidates, cap);
    const accepted = next.slice(latest.current.length);
    candidates.slice(accepted.length).forEach((item) => item.previewUrl && URL.revokeObjectURL(item.previewUrl)); // did not fit
    commit(next);
    accepted.forEach((item, i) => startUpload(item.key, usable[i]));
    if (skipped) problem(`${skipped} ${skipped === 1 ? "image" : "images"} did not fit: one edit takes at most ${cap}.`);
    if (accepted.length) setAnnouncement(accepted.length === 1 ? `Image ${next.length} added.` : `${accepted.length} images added.`);
    return { added: accepted.length, skipped, keys: accepted.map((item) => item.key), problems };
  }, [cap, commit, masterLimitMb, note, startUpload, uploadLimitMb]);

  /** Add images the server already has (Edit this on a result). */
  const addKnown = useCallback((images: KnownImage[]): AddOutcome => {
    const candidates = images.map<TrayItem>((image) => ({
      key: newKey(), name: image.name, state: "ready", progress: 1, ref: { image_id: image.imageId }, thumbUrl: image.thumbUrl, fullUrl: image.url ?? null,
      previewUrl: null, width: image.width, height: image.height, hasAlpha: image.hasAlpha, missing: false, master: image.master ?? null,
    }));
    const { items: next, skipped } = addItems(latest.current, candidates, cap);
    commit(next);
    const added = images.length - skipped;
    if (added) setAnnouncement(added === 1 ? `Image ${next.length} added.` : `${added} images added.`);
    return { added, skipped, keys: candidates.slice(0, added).map((item) => item.key), problems: [] };
  }, [cap, commit]);

  /** Replace the whole tray (Reuse): what it held is let go first. */
  const replaceWith = useCallback((images: KnownImage[], region?: { index: number; input: RunInput; edge: Edge }): AddOutcome => {
    latest.current.forEach(release);
    commit([]);
    setShapeKey(null);
    const outcome = addKnown(images);
    const key = region ? outcome.keys[region.index] : undefined;
    if (region && key) {
      // the region of an earlier edit comes back with it, as the server's own copy of the mask picture; the editor reads it when it is opened
      const mask: TrayMask = {
        history: { ops: [], undone: [] }, base: null, work: { width: region.input.width, height: region.input.height }, edge: region.edge, share: null,
        state: "ready", ref: { image_id: region.input.id }, url: region.input.url, fromRun: true,
      };
      commit(latest.current.map((item) => (item.key === key ? { ...item, mask } : item)));
    }
    return outcome;
  }, [addKnown, commit, release]);

  /** A region was marked on a picture (the mask editor is done): it replaces any region the picture had, and any other picture's (an edit has one region), and goes up like a picture does. */
  const setMask = useCallback((key: string, result: MaskResult) => {
    const item = latest.current.find((i) => i.key === key);
    if (!item) return;
    latest.current.forEach((other) => other.mask && releaseMask(other));
    const url = URL.createObjectURL(result.blob);
    const mask: TrayMask = {
      history: result.history, base: result.base, work: result.work, edge: result.edge, share: result.share, state: "uploading", ref: null, url, fromRun: false,
    };
    commit(latest.current.map((other) => (other.key === key ? { ...other, mask } : other.mask ? { ...other, mask: null } : other)));
    setAnnouncement(`Region marked on image ${positionOf(latest.current, key)}.`);
    const { promise, abort } = uploadImage(result.blob);
    maskAborts.current.set(key, abort);
    const stale = () => !latest.current.find((i) => i.key === key)?.mask || latest.current.find((i) => i.key === key)?.mask?.url !== url;
    promise.then(
      (uploaded) => {
        maskAborts.current.delete(key);
        if (stale()) {
          void api.deleteUpload(uploaded.upload_id).catch(() => undefined); // the region was changed or taken off while it went up
          return;
        }
        commit(latest.current.map((i) => (i.key === key && i.mask ? { ...i, mask: { ...i.mask, state: "ready", ref: { upload_id: uploaded.upload_id } } } : i)));
      },
      (error: unknown) => {
        maskAborts.current.delete(key);
        if (error instanceof DOMException && error.name === "AbortError") return;
        if (!stale()) {
          URL.revokeObjectURL(url);
          commit(latest.current.map((i) => (i.key === key ? { ...i, mask: null } : i)));
        }
        note(`The marked region could not be uploaded: ${error instanceof Error ? error.message : "try marking it again."}`);
      },
    );
  }, [commit, note, releaseMask]);

  /** Take the region off a picture. */
  const clearMask = useCallback((key: string) => {
    const item = latest.current.find((i) => i.key === key);
    if (!item?.mask) return;
    releaseMask(item);
    commit(latest.current.map((i) => (i.key === key ? { ...i, mask: null } : i)));
    setAnnouncement(`Region taken off image ${positionOf(latest.current, key)}.`);
  }, [commit, releaseMask]);

  const remove = useCallback((key: string) => {
    const item = latest.current.find((i) => i.key === key);
    if (!item) return;
    const position = positionOf(latest.current, key);
    release(item);
    commit(removeItem(latest.current, key));
    setShapeKey((current) => (current === key ? null : current));
    setAnnouncement(`Image ${position} removed.`);
  }, [commit, release]);

  const moveTo = useCallback((key: string, toIndex: number) => {
    const next = moveItem(latest.current, key, toIndex);
    commit(next);
    setAnnouncement(`Moved to position ${positionOf(next, key)}.`);
  }, [commit]);

  const moveBy = useCallback((key: string, delta: number) => {
    const next = moveByInList(latest.current, key, delta);
    commit(next);
    setAnnouncement(`Moved to position ${positionOf(next, key)}.`);
  }, [commit]);

  const markMissing = useCallback((key: string) => patch(key, { missing: true }), [patch]);

  /** After an edit was sent the server owns copies of the images (and has used up the staged uploads), so the tray
   *  now points at those copies and stays usable for the next try. Each tile keeps its place and its key. */
  const adoptRun = useCallback((run: ImageRun) => {
    const pictures = run.inputs.filter((input) => input.role !== "mask"); // a local edit's mask is the last input and has no tile of its own: it belongs to the picture it was marked on
    const maskInput = run.inputs.find((input) => input.role === "mask");
    if (pictures.length !== latest.current.length) return;
    commit(latest.current.map((item, i) => {
      if (item.previewUrl) URL.revokeObjectURL(item.previewUrl);
      const input = pictures[i];
      let mask = item.mask ?? null;
      if (mask && maskInput) {
        if (mask.url?.startsWith("blob:")) URL.revokeObjectURL(mask.url);
        mask = { ...mask, state: "ready", ref: { image_id: maskInput.id }, url: maskInput.url }; // the server's copy replaces the staged upload it used up
      }
      return { ...item, state: "ready", progress: 1, ref: { image_id: input.id }, thumbUrl: input.thumb_url ?? input.url, fullUrl: input.url, previewUrl: null,
        width: input.width, height: input.height, hasAlpha: input.has_alpha, missing: false, mask };
    }));
  }, [commit]);

  // Leaving the page: stop what is still going up and free the previews.
  useEffect(() => () => {
    latest.current.forEach((item) => {
      aborts.current.get(item.key)?.();
      maskAborts.current.get(item.key)?.();
      if (item.previewUrl) URL.revokeObjectURL(item.previewUrl);
      if (item.mask?.url?.startsWith("blob:")) URL.revokeObjectURL(item.mask.url);
    });
  }, []);

  return {
    items, cap, shapeKey, setShapeKey, notes, announcement, room: room(items, cap),
    note, addFiles, addKnown, replaceWith, remove, moveTo, moveBy, markMissing, adoptRun, dismissNote, setMask, clearMask,
  };
}
