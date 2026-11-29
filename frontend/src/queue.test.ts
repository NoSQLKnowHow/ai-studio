import { describe, expect, it } from "vitest";
import { aboutWords, applyMove, applyRunNext, canRunNext, canStep, clockText, doneByWords, groupedWords, jobSubWords, kindWords, modelChangeWords, moveForSlot, movedWords, pausedWords, runningWords, slotAt, stepMove, summaryWords } from "./queue";
import type { QueueItem, QueueListing } from "./types";

// What the Queue panel works out before it asks the server anything (DESIGN.md section 40, criteria 306 to 313). All of it is pure, so it is tried exactly, and the moves are
// tried against a plain list, for every list up to six jobs and every job and place, since the classic mistake of dragging is one too many or too few.

const job = (id: string, over: Partial<QueueItem> = {}): QueueItem => ({ id, kind: "image", title: `job ${id}`, draft: false, movable: true, position: null, ...over });
const jobs = (n: number): QueueItem[] => Array.from({ length: n }, (_, i) => job(String.fromCharCode(97 + i), { position: i + 1 }));
const ids = (items: readonly QueueItem[]) => items.map((item) => item.id).join("");

describe("kindWords: the model a job needs, as the panel says it", () => {
  it("names each kind, and a drawing is a drawing although it is made with the image model", () => {
    expect([kindWords("image"), kindWords("music"), kindWords("vector"), kindWords("speech"), kindWords("voice")]).toEqual(["Image", "Music", "Drawing", "Speech", "Voice"]);
  });

  it("says job for a kind a newer server has", () => {
    expect(kindWords("hologram" as never)).toBe("Job");
  });
});

describe("slotAt: where a job dragged to a height would land", () => {
  const rows = [{ top: 0, bottom: 40 }, { top: 44, bottom: 84 }, { top: 88, bottom: 128 }];   // three rows, 4 px apart

  it.each([[-50, 0], [0, 0], [20, 0], [20.5, 1], [60, 1], [64.5, 2], [100, 2], [108.5, 3], [500, 3]])("at %s it is slot %s", (y, slot) => {
    expect(slotAt(rows, y)).toBe(slot);
  });

  it("is slot 0 where there are no rows", () => {
    expect(slotAt([], 50)).toBe(0);
  });

  it("changes half way through a row, which is where a hand expects the line to move", () => {
    expect(slotAt(rows, 63.9)).toBe(1);   // the middle of the second row is 64
    expect(slotAt(rows, 64.1)).toBe(2);
  });
});

describe("moveForSlot: the request that puts a job in a place", () => {
  it("is before the job now in that place, or after the last for the end", () => {
    const items = jobs(4);
    expect(moveForSlot(items, 3, 0)).toEqual({ id: "d", before: "a" });
    expect(moveForSlot(items, 0, 3)).toEqual({ id: "a", before: "d" });
    expect(moveForSlot(items, 0, 4)).toEqual({ id: "a", after: "d" });
    expect(moveForSlot(items, 1, 4)).toEqual({ id: "b", after: "d" });
  });

  it("is nothing where the job already is: in front of itself or after itself", () => {
    const items = jobs(4);
    for (let i = 0; i < 4; i++) {
      expect(moveForSlot(items, i, i)).toBeNull();
      expect(moveForSlot(items, i, i + 1)).toBeNull();
    }
  });

  it("is nothing for places and jobs that are not there", () => {
    const items = jobs(3);
    expect(moveForSlot(items, -1, 1)).toBeNull();
    expect(moveForSlot(items, 3, 0)).toBeNull();
    expect(moveForSlot(items, 0, -1)).toBeNull();
    expect(moveForSlot(items, 0, 4)).toBeNull();
    expect(moveForSlot(items, 0.5, 2)).toBeNull();
    expect(moveForSlot([], 0, 0)).toBeNull();
  });

  it("never names the job itself as the one to go next to", () => {
    for (let n = 1; n <= 6; n++) {
      const items = jobs(n);
      for (let from = 0; from < n; from++) {
        for (let slot = 0; slot <= n; slot++) {
          const move = moveForSlot(items, from, slot);
          if (move) expect(move.before ?? move.after).not.toBe(move.id);
        }
      }
    }
  });
});

describe("applyMove: the queue as it will be", () => {
  it("puts a job before or after another and numbers the places again", () => {
    const items = jobs(4);
    expect(ids(applyMove(items, { id: "d", before: "a" }))).toBe("dabc");
    expect(ids(applyMove(items, { id: "a", after: "c" }))).toBe("bcad");
    expect(applyMove(items, { id: "d", before: "a" }).map((item) => item.position)).toEqual([1, 2, 3, 4]);
  });

  it("changes nothing for a request that names a job that is not there, or the job itself, or nothing", () => {
    const items = jobs(3);
    for (const move of [{ id: "x", before: "a" }, { id: "a", before: "x" }, { id: "a", before: "a" }, { id: "a" }]) expect(ids(applyMove(items, move))).toBe("abc");
  });

  it("does not change the list it is given", () => {
    const items = jobs(3);
    applyMove(items, { id: "c", before: "a" });
    expect(ids(items)).toBe("abc");
  });

  it("keeps everything else about each job", () => {
    const items = [job("a", { kind: "music", draft: true }), job("b", { movable: false })];
    expect(applyMove(items, { id: "b", before: "a" })).toEqual([{ ...items[1], position: 1 }, { ...items[0], position: 2 }]);
  });
});

describe("a drop and a plain list agree, for every list up to six jobs and every job and place", () => {
  it("moves the job to where the line showed", () => {
    for (let n = 1; n <= 6; n++) {
      const items = jobs(n);
      for (let from = 0; from < n; from++) {
        for (let slot = 0; slot <= n; slot++) {
          const move = moveForSlot(items, from, slot);
          const rest = items.filter((_, i) => i !== from);
          const at = slot - (slot > from ? 1 : 0);                                       // the line was drawn before the job now in `slot`, and the job itself is no longer there
          const expected = [...rest.slice(0, at), items[from], ...rest.slice(at)];
          expect(ids(move ? applyMove(items, move) : items), `n=${n} from=${from} slot=${slot}`).toBe(ids(expected));
        }
      }
    }
  });
});

describe("the arrows", () => {
  it("put a job before the one above it, or after the one below it", () => {
    const items = jobs(3);
    expect(stepMove(items, 1, -1)).toEqual({ id: "b", before: "a" });
    expect(stepMove(items, 1, 1)).toEqual({ id: "b", after: "c" });
  });

  it("do nothing at the ends", () => {
    const items = jobs(3);
    expect(stepMove(items, 0, -1)).toBeNull();
    expect(stepMove(items, 2, 1)).toBeNull();
    expect(canStep(items, 0, -1)).toBe(false);
    expect(canStep(items, 2, 1)).toBe(false);
    expect(canStep(items, 0, 1) && canStep(items, 2, -1)).toBe(true);
  });

  it("do nothing for a job that has started, but another job can be moved past it", () => {
    const items = [job("a"), job("b", { movable: false }), job("c")];
    expect(canStep(items, 1, -1) || canStep(items, 1, 1)).toBe(false);
    expect(stepMove(items, 1, 1)).toBeNull();
    expect(stepMove(items, 0, 1)).toEqual({ id: "a", after: "b" });      // a goes after the started one
    expect(stepMove(items, 2, -1)).toEqual({ id: "c", before: "b" });    // and c before it
  });

  it("do nothing for a job that is not in the list", () => {
    expect(canStep(jobs(2), 5, -1)).toBe(false);
    expect(stepMove(jobs(2), 5, 1)).toBeNull();
  });
});

describe("movedWords: what a screen reader is told", () => {
  it("says the job's words and its new place", () => {
    const items = applyMove(jobs(3), { id: "c", before: "a" });
    expect(movedWords(items, "c")).toBe("Moved “job c” to place 1 of 3.");
    expect(movedWords(items, "b")).toBe("Moved “job b” to place 3 of 3.");
  });

  it("says nothing for a job that is not there", () => {
    expect(movedWords(jobs(2), "x")).toBeNull();
    expect(movedWords([], "a")).toBeNull();
  });
});


// ---------------------------------------------------------------- queue smarts (DESIGN.md section 47): the words and the times
// A clock is tried in UTC and en-GB, so that the answer does not depend on where the tests run; the page itself leaves both out and says the person's own.
const NOON = Date.parse("2026-11-29T14:19:00Z");
const UTC = ["UTC", "en-GB"] as const;
const listing = (queued: QueueItem[], over: Partial<QueueListing> = {}): QueueListing => ({ running: null, queued, cap: 10, paused: false, total_s: null, model_changes: 0, ...over });

describe("how long and by when", () => {
  it("says a time as a person would, and nothing where there is none", () => {
    expect(aboutWords(154)).toBe("about 3 minutes");
    expect(aboutWords(40)).toBe("about 40 seconds");
    expect(aboutWords(3900)).toBe("about 1 hour 5 minutes");
    expect(aboutWords(null)).toBeNull();
    expect(aboutWords(undefined)).toBeNull();
  });

  it("says when a job should be done by the page's own clock, from the seconds the server gave", () => {
    expect(clockText(new Date("2026-11-29T14:20:00Z"), ...UTC)).toBe("14:20");
    expect(doneByWords(60, NOON, ...UTC)).toBe("done by 14:20");
    expect(doneByWords(0, NOON, ...UTC)).toBe("done by 14:19");
    expect(doneByWords(3600, NOON, ...UTC)).toBe("done by 15:19");
    expect(doneByWords(null, NOON, ...UTC)).toBeNull();  // the first job with no estimate: nothing after it is told
  });

  it("gives a waiting job's second line: how long, by when, and a model change marked", () => {
    expect(jobSubWords(job("a", { estimate_s: 154, eta_s: 60, model_change: true }), NOON, ...UTC)).toEqual(["about 3 minutes", "done by 14:20", "changes the model in memory"]);
    expect(jobSubWords(job("a", { estimate_s: 154, eta_s: null, model_change: false }), NOON, ...UTC)).toEqual(["about 3 minutes"]);  // a time of its own, but nobody can say when it starts
    expect(jobSubWords(job("a"), NOON, ...UTC)).toEqual([]);  // a job nothing is known of says nothing
    expect(jobSubWords(job("a", { model_change: true }), NOON, ...UTC)).toEqual(["changes the model in memory"]);
  });

  it("says what the job that is going has left, or that it is taking longer than the same kind of job did", () => {
    expect(runningWords(job("r", { estimate_s: 300, remaining_s: 120, elapsed_s: 180 }))).toBe("about 2 minutes left");
    expect(runningWords(job("r", { estimate_s: 300, remaining_s: 0, elapsed_s: 400 }))).toBe("taking longer than the same kind of job did");
    expect(runningWords(job("r", { estimate_s: null, remaining_s: null }))).toBeNull();
    expect(runningWords(job("r"))).toBeNull();
    expect(runningWords(null)).toBeNull();
  });
});

describe("the line at the head of the panel", () => {
  it("counts the model changes, in the singular and the plural", () => {
    expect(modelChangeWords(0)).toBe("no model changes");
    expect(modelChangeWords(1)).toBe("1 model change");
    expect(modelChangeWords(3)).toBe("3 model changes");
  });

  it("says how many wait, how long they take in all, by when, and the model changes", () => {
    const line = summaryWords(listing(jobs(3), { running: job("r", { movable: false }), total_s: 1500, model_changes: 2 }), NOON, ...UTC);
    expect(line).toBe("3 waiting · about 25 minutes in all · done by 14:44 · 2 model changes");
  });

  it("says that the time is not known yet, once, where any job's time is not known", () => {
    expect(summaryWords(listing(jobs(2), { total_s: null, model_changes: 1 }), NOON, ...UTC)).toBe("2 waiting · time not known yet · 1 model change");
  });

  it("says nothing is waiting, and adds the time only for a job that is going", () => {
    expect(summaryWords(listing([]), NOON, ...UTC)).toBe("Nothing is waiting");
    expect(summaryWords(listing([], { running: job("r", { movable: false }), total_s: 120 }), NOON, ...UTC)).toBe("Nothing is waiting · about 2 minutes in all · done by 14:21");
  });

  it("leaves out the model changes where an older server does not send them", () => {
    expect(summaryWords({ running: null, queued: jobs(2), cap: 10 }, NOON, ...UTC)).toBe("2 waiting · time not known yet");
  });
});

describe("Pause, and what grouping did", () => {
  it("says what a pause means now: the job going finishes, and then nothing starts", () => {
    expect(pausedWords(listing([]))).toBeNull();
    expect(pausedWords(listing([], { paused: true, running: job("r", { movable: false }) }))).toBe("Paused: the job that is going will finish, and then nothing new is started until you resume.");
    expect(pausedWords(listing([], { paused: true }))).toBe("Paused: nothing is started until you resume. Jobs can still be added, moved and canceled.");
  });

  it("says what grouping did, and that there was nothing to do", () => {
    expect(groupedWords({ changed: true, before: 4, after: 1, previous_order: [] })).toBe("Grouped by model: 4 model changes became 1 model change.");
    expect(groupedWords({ changed: false, before: 1, after: 1, previous_order: [] })).toBe("Already grouped: 1 model change.");
    expect(groupedWords({ changed: false, before: 0, after: 0, previous_order: [] })).toBe("Nothing to group.");
  });
});

describe("Run next", () => {
  it("is for a job that can be moved and is not first already", () => {
    const items = [job("a", { position: 1 }), job("b", { position: 2 }), job("c", { position: 3, movable: false })];
    expect([0, 1, 2].map((i) => canRunNext(items, i))).toEqual([false, true, false]);
    expect(canRunNext(items, 7)).toBe(false);
  });

  it("puts the job first and renumbers the places, as the server will", () => {
    const after = applyRunNext(jobs(4), "c");
    expect(ids(after)).toBe("cabd");
    expect(after.map((item) => item.position)).toEqual([1, 2, 3, 4]);
    expect(ids(applyRunNext(jobs(3), "a"))).toBe("abc");
    expect(ids(applyRunNext(jobs(3), "nobody"))).toBe("abc");  // a job that is not there changes nothing
  });
});
