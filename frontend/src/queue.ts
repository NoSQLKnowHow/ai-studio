// Reordering the queue (DESIGN.md section 40): what the Queue panel works out before it asks the server anything. All of it is pure. A person moves a waiting job by dragging
// it, or by the arrows beside it; either way the request names the waiting job to put it before or after, and not a place number, so that a queue that changed while they
// were dragging cannot send it somewhere they did not mean.

import type { QueueGrouped, QueueItem, QueueKind, QueueListing, QueueMove } from "./types";
import { aboutText } from "./video";

/** What the panel calls the model a job needs: a drawing is made with the image model, but it is called a drawing, as its tab is. A voice is a sample or a new voice made
 *  for the Speech tab, which has no card of its own. A kind from a newer server is just a job. */
const KIND_WORDS: Record<QueueKind, string> = { image: "Image", music: "Music", vector: "Drawing", speech: "Speech", video: "Video", voice: "Voice" };
export const kindWords = (kind: QueueKind): string => KIND_WORDS[kind] ?? "Job";

/** The place a job dragged to height `y` would take: 0 is before the first waiting job and `rects.length` is after the last. A job is passed when the pointer is below
 *  the middle of its row, so the line that shows where it will go changes half way through each row, which is where a hand expects it to. `rects` are the rows' boxes
 *  from top to bottom. */
export function slotAt(rects: readonly { top: number; bottom: number }[], y: number): number {
  return rects.filter((rect) => y > (rect.top + rect.bottom) / 2).length;
}

/** The request that puts `items[from]` in `slot` (0 = in front of the first, `items.length` = after the last), or null where that is where it already is: just in front
 *  of itself, or just after itself. */
export function moveForSlot(items: readonly QueueItem[], from: number, slot: number): QueueMove | null {
  const n = items.length;
  if (!Number.isInteger(from) || !Number.isInteger(slot) || from < 0 || from >= n || slot < 0 || slot > n) return null;
  if (slot === from || slot === from + 1) return null;
  const id = items[from].id;
  return slot < n ? { id, before: items[slot].id } : { id, after: items[n - 1].id };
}

/** Whether the arrow in `direction` (-1 up, 1 down) does anything for `items[index]`: it can be moved at all, and there is a job to go past. The job it goes past may be one
 *  that has started: a started job cannot be moved, but a job can be put in front of it or behind it. */
export function canStep(items: readonly QueueItem[], index: number, direction: -1 | 1): boolean {
  return !!items[index]?.movable && !!items[index + direction];
}

/** The request for an arrow: up puts the job before the one above it, down puts it after the one below; null at the ends and for a job that cannot be moved. */
export function stepMove(items: readonly QueueItem[], index: number, direction: -1 | 1): QueueMove | null {
  if (!canStep(items, index, direction)) return null;
  const id = items[index].id;
  const next = items[index + direction].id;
  return direction < 0 ? { id, before: next } : { id, after: next };
}

/** The waiting jobs as they will be once the server has done what `move` asks, with their places renumbered. Shown at once so that a drop does not wait for the network;
 *  the server's own answer replaces it. A request that names a job that is not there changes nothing. */
export function applyMove(items: readonly QueueItem[], move: QueueMove): QueueItem[] {
  const target = move.before ?? move.after;
  const moving = items.find((item) => item.id === move.id);
  if (!moving || !target || target === move.id || !items.some((item) => item.id === target)) return [...items];
  const rest = items.filter((item) => item.id !== move.id);
  const at = rest.findIndex((item) => item.id === target) + (move.before !== undefined ? 0 : 1);
  return [...rest.slice(0, at), moving, ...rest.slice(at)].map((item, index) => ({ ...item, position: index + 1 }));
}

/** What a screen reader is told when a job has been moved: its words and its new place. Nothing for a job that is not in the list. */
export function movedWords(items: readonly QueueItem[], id: string): string | null {
  const index = items.findIndex((item) => item.id === id);
  return index < 0 ? null : `Moved “${items[index].title}” to place ${index + 1} of ${items.length}.`;
}

// ------------------------------------------------------------------ what 1.28 adds: how long, done by, model changes, Pause (DESIGN.md section 47)
// The server works every time out (from how long the same kind of job took on this machine); these say it in words. None of them guesses: a job with no estimate says nothing of
// its time, and a line with one such job in it says that the time is not known yet.

/** A clock time as a person reads it ("14:20", "2:20 PM" where that is the habit). `timeZone` and `locale` are for tests; the page leaves them out and gets the person's own. */
export function clockText(at: Date, timeZone?: string, locale?: string): string {
  return new Intl.DateTimeFormat(locale, { hour: "numeric", minute: "2-digit", timeZone }).format(at);
}

/** "about 3 minutes", or null where there is no time. */
export function aboutWords(seconds: number | null | undefined): string | null {
  return seconds === null || seconds === undefined ? null : `about ${aboutText(seconds)}`;
}

/** "done by 14:20" for a time `seconds` from `fetchedAt` (when the server gave the listing, in the page's own milliseconds: the seconds are the server's and a clock is the page's, so a
 *  page whose clock is wrong still says how long, and says a time that is right by its own clock), or null where the time is not known. */
export function doneByWords(seconds: number | null | undefined, fetchedAt: number, timeZone?: string, locale?: string): string | null {
  return seconds === null || seconds === undefined ? null : `done by ${clockText(new Date(fetchedAt + seconds * 1000), timeZone, locale)}`;
}

/** The second line of a waiting job: how long it takes and when it should be done, with a model change marked. Empty where nothing is known and the model stays the same. */
export function jobSubWords(item: QueueItem, fetchedAt: number, timeZone?: string, locale?: string): string[] {
  return [aboutWords(item.estimate_s), doneByWords(item.eta_s, fetchedAt, timeZone, locale), item.model_change ? "changes the model in memory" : null].filter((part): part is string => part !== null);
}

/** What the job that is going has left, in words: "about 2 minutes left", or that it is taking longer than the same kind of job did, or null where nothing is known. */
export function runningWords(item: QueueItem | null): string | null {
  if (!item || item.estimate_s === null || item.estimate_s === undefined) return null;
  if (item.remaining_s !== null && item.remaining_s !== undefined && item.remaining_s > 0) return `about ${aboutText(item.remaining_s)} left`;
  return "taking longer than the same kind of job did";
}

/** "no model changes", "1 model change", "3 model changes". */
export function modelChangeWords(count: number): string {
  return count === 0 ? "no model changes" : count === 1 ? "1 model change" : `${count} model changes`;
}

/** The line at the head of the panel: how many wait, how long the whole line takes and by when, and the model changes. A line with a job of no known time says so once. */
export function summaryWords(listing: QueueListing, fetchedAt: number, timeZone?: string, locale?: string): string {
  const waiting = listing.queued.length;
  const parts = [waiting === 0 ? "Nothing is waiting" : `${waiting} waiting`];
  if (waiting > 0 || listing.running) {
    const total = aboutWords(listing.total_s);
    parts.push(total ? `${total} in all` : "time not known yet");
    const by = doneByWords(listing.total_s, fetchedAt, timeZone, locale);
    if (by) parts.push(by);
  }
  if (waiting > 0 && listing.model_changes !== undefined) parts.push(modelChangeWords(listing.model_changes));
  return parts.join(" · ");
}

/** What Pause means right now, for the line under the buttons; null when the queue is not paused. */
export function pausedWords(listing: QueueListing): string | null {
  if (!listing.paused) return null;
  return listing.running
    ? "Paused: the job that is going will finish, and then nothing new is started until you resume."
    : "Paused: nothing is started until you resume. Jobs can still be added, moved and canceled.";
}

/** What was done by Group by model, for the line and the screen reader. */
export function groupedWords(grouped: QueueGrouped): string {
  if (!grouped.changed) return grouped.before === 0 ? "Nothing to group." : `Already grouped: ${modelChangeWords(grouped.before)}.`;
  return `Grouped by model: ${modelChangeWords(grouped.before)} became ${modelChangeWords(grouped.after)}.`;
}

/** Whether Run next does anything for `items[index]`: it can be moved at all, and it is not first already. */
export function canRunNext(items: readonly QueueItem[], index: number): boolean {
  return !!items[index]?.movable && index > 0;
}

/** The waiting jobs as they will be once Run next has done its work: the job first, the rest as they were, places renumbered; shown at once, and replaced by the server's answer. */
export function applyRunNext(items: readonly QueueItem[], id: string): QueueItem[] {
  const moving = items.find((item) => item.id === id);
  if (!moving) return [...items];
  return [moving, ...items.filter((item) => item.id !== id)].map((item, index) => ({ ...item, position: index + 1 }));
}
