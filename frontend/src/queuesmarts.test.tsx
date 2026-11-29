import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { QueueMenu } from "./components/QueuePanel";
import { server, type Call } from "./speechTestSupport";
import { STATUS } from "./testdata";
import type { QueueItem, QueueListing, Status } from "./types";

// The Queue panel's 1.28 additions (DESIGN.md section 47, criteria 501 to 512), on the screen: the line at its head, each job's time, Pause and Resume, Run next, and Group by model
// with its way back. The words and the clock arithmetic are tried in queue.test.ts, and the server's side in test_queue_smarts.py; this is the part that puts them in front of a person,
// and sends what the server is to be told. What these protect: no button does anything the server was not asked, a refusal is said in the server's words, and a paused queue says so
// even when nothing is waiting (a studio that was told to hold must not look idle).

const item = (id: string, over: Partial<QueueItem> = {}): QueueItem => ({
  id, kind: "image", title: `job ${id}`, draft: false, movable: true, position: null, estimate_s: 154, eta_s: 154, model_change: false, ...over,
});
const GOING: QueueItem = { id: "run", kind: "image", title: "going now", draft: false, movable: false, position: null, estimate_s: 300, elapsed_s: 180, remaining_s: 120 };
const listing = (ids: readonly string[], over: Partial<QueueListing> = {}, items: Record<string, Partial<QueueItem>> = {}): QueueListing => ({
  running: GOING, queued: ids.map((id, i) => item(id, { position: i + 1, eta_s: 120 + 154 * (i + 1), ...items[id] })), cap: 10, paused: false, total_s: 120 + 154 * ids.length, model_changes: 0, ...over,
});
const statusWith = (order: readonly string[], over: Partial<Status["queue"]> = {}): Status => ({
  ...STATUS, queue: { running: "run", queued: order.length, cap: 10, enlarge_waiting: [], order: [...order], paused: false, ...over },
});

const flush = () => act(async () => {
  for (let i = 0; i < 10; i++) await Promise.resolve();
});

const method = (call: Call) => call.init?.method ?? "GET";
const bodyOf = (call: Call) => (call.init?.body ? JSON.parse(call.init.body as string) : null);
const posts = (calls: Call[], path: string) => calls.filter((c) => c.url === `/api/queue/${path}` && method(c) === "POST");
const gets = (calls: Call[]) => calls.filter((c) => c.url === "/api/queue" && method(c) === "GET").length;

/** A stand-in for the server's queue: it keeps the order and whether it is paused, and does what each route does. `refuse` makes one route answer with an error. */
function queueServer(start: readonly string[], options: { refuse?: Record<string, { status: number; body: unknown }>; groupTo?: readonly string[]; groupedBefore?: number; groupedAfter?: number } = {}) {
  let order = [...start];
  let paused = false;
  const calls = server((call) => {
    const path = call.url.replace("/api/queue", "").replace(/^\//, "");
    const refusal = options.refuse?.[path];
    if (refusal && method(call) === "POST") return refusal;
    if (path === "" && method(call) === "GET") return { body: listing(order, { paused }) };
    if (path === "pause") { paused = true; return { body: listing(order, { paused }) }; }
    if (path === "resume") { paused = false; return { body: listing(order, { paused }) }; }
    if (path === "run-next") {
      const { id } = bodyOf(call) as { id: string };
      order = [id, ...order.filter((x) => x !== id)];
      return { body: listing(order, { paused }) };
    }
    if (path === "group") {
      const previous = [...order];
      const changed = !!options.groupTo;
      if (options.groupTo) order = [...options.groupTo];
      return { body: { ...listing(order, { paused, model_changes: changed ? options.groupedAfter ?? 1 : 0 }), grouped: { changed, before: options.groupedBefore ?? 3, after: options.groupedAfter ?? 1, previous_order: previous } } };
    }
    if (path === "order") {
      order = [...(bodyOf(call) as { ids: string[] }).ids];
      return { body: listing(order, { paused }) };
    }
    return { status: 404, body: { detail: "n/a", code: "not_found" } };
  });
  return { calls, now: () => [...order] };
}

async function open(order: readonly string[], options: Parameters<typeof queueServer>[1] = {}, status: Status = statusWith(order)) {
  const stub = queueServer(order, options);
  const view = render(<QueueMenu status={status} />);
  fireEvent.click(screen.getByRole("button", { name: /^Queue:/ }));
  await flush();
  return { ...stub, ...view };
}

const action = (name: string) => document.querySelector(`button[data-action="${name}"]`) as HTMLButtonElement | null;
const press = async (name: string) => {
  fireEvent.click(action(name)!);
  await flush();
};
const titles = () => Array.from(document.querySelectorAll("li[data-row] .queue-title"), (el) => el.textContent);
const note = (name: string) => document.querySelector(`[data-note="${name}"]`)?.textContent ?? null;

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("what the panel says of the times (criteria 501, 502)", () => {
  it("heads the panel with how many wait, how long they take in all, by when, and how many model changes", async () => {
    await open(["a", "b", "c"]);
    expect(note("queue-summary")).toMatch(/^3 waiting · about 10 minutes in all · done by \d{1,2}:\d{2}.* · no model changes$/);
  });

  it("gives each waiting job its own time and when it should be done, and the job going what it has left", async () => {
    await open(["a", "b"]);
    const times = Array.from(document.querySelectorAll("li[data-row] [data-note='job-time']"), (el) => el.textContent);
    expect(times).toHaveLength(2);
    expect(times[0]).toMatch(/^about 3 minutes done by \d{1,2}:\d{2}/);  // with a space between the parts, for a screen reader
    expect(note("running-time")).toBe("about 2 minutes left");
  });

  it("marks a job that needs another model, and says nothing of a time it does not have", async () => {
    server((call) => (call.url === "/api/queue" ? { body: listing(["a", "b"], { total_s: null, model_changes: 1 }, { a: { estimate_s: null, eta_s: null }, b: { estimate_s: null, eta_s: null, model_change: true } }) } : { body: {} }));
    render(<QueueMenu status={statusWith(["a", "b"])} />);
    fireEvent.click(screen.getByRole("button", { name: /^Queue:/ }));
    await flush();
    expect(note("queue-summary")).toBe("2 waiting · time not known yet · 1 model change");
    const rows = Array.from(document.querySelectorAll("li[data-row]"));
    expect(rows[0].querySelector("[data-note='job-time']")).toBeNull();  // nothing is known of the first: no line at all
    expect(rows[1].querySelector("[data-note='job-time']")?.textContent).toBe("changes the model in memory");
    expect(rows[1].querySelector(".queue-change")).not.toBeNull();
  });
});

describe("Pause and Resume (criteria 503 to 505)", () => {
  it("sends Pause, shows that the queue is paused and what that means, and offers Resume", async () => {
    const { calls } = await open(["a", "b"]);
    expect(action("pause")?.textContent).toContain("Pause");
    expect(note("paused")).toBeNull();
    await press("pause");
    expect(posts(calls, "pause")).toHaveLength(1);
    expect(action("pause")).toBeNull();
    expect(action("resume")?.textContent).toContain("Resume");
    expect(note("paused")).toBe("Paused: the job that is going will finish, and then nothing new is started until you resume.");
  });

  it("sends Resume, and the paused line goes", async () => {
    const { calls } = await open(["a"]);
    await press("pause");
    await press("resume");
    expect(posts(calls, "resume")).toHaveLength(1);
    expect(action("pause")).not.toBeNull();
    expect(note("paused")).toBeNull();
  });

  it("tells a screen reader what was done", async () => {
    await open(["a"]);
    await press("pause");
    expect(Array.from(document.querySelectorAll("[role='status']"), (el) => el.textContent)).toContain("The queue is paused.");
    await press("resume");
    expect(Array.from(document.querySelectorAll("[role='status']"), (el) => el.textContent)).toContain("The queue is running again.");
  });

  it("is shown on the header button, even with nothing going or waiting: a paused studio must not look idle", () => {
    server(() => ({ body: listing([], { running: null, paused: true, total_s: 0 }) }));
    render(<QueueMenu status={statusWith([], { running: null, paused: true })} />);
    const button = screen.getByRole("button", { name: "Queue: paused, nothing waiting" });
    expect(button.className).toContain("is-paused");
    expect(button.textContent).toContain("Paused");
  });

  it("is not there with nothing going, nothing waiting and no pause (as before 1.28)", () => {
    server(() => ({ body: listing([]) }));
    render(<QueueMenu status={statusWith([], { running: null })} />);
    expect(screen.queryByRole("button", { name: /^Queue:/ })).toBeNull();
  });

  it("names the pause on the button where jobs wait as well", () => {
    server(() => ({ body: listing(["a"]) }));
    render(<QueueMenu status={statusWith(["a"], { paused: true })} />);
    expect(screen.getByRole("button", { name: "Queue: paused, 1 waiting" })).toBeTruthy();
  });

  it("looks at the queue again when another page pauses it (the signature includes the pause)", async () => {
    const { calls, rerender } = await open(["a"]);
    const before = gets(calls);
    rerender(<QueueMenu status={statusWith(["a"], { paused: true })} />);
    await flush();
    expect(gets(calls)).toBe(before + 1);
    rerender(<QueueMenu status={statusWith(["a"], { paused: true })} />);  // the same again: nothing to look at
    await flush();
    expect(gets(calls)).toBe(before + 1);
  });
});

describe("Run next (criterion 506)", () => {
  it("is on every waiting job but the first, and sends the job's id", async () => {
    const { calls } = await open(["a", "b", "c"]);
    expect(within(document.querySelector('li[data-row="a"]') as HTMLElement).queryByRole("button", { name: /^Run “/ })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Run “job c” next" }));
    await flush();
    expect(posts(calls, "run-next").map(bodyOf)).toEqual([{ id: "c" }]);
    expect(titles()).toEqual(["job c", "job a", "job b"]);
  });

  it("is not on a job that has started, which cannot be moved", async () => {
    server(() => ({ body: listing(["a", "b"], {}, { b: { movable: false } }) }));
    render(<QueueMenu status={statusWith(["a", "b"])} />);
    fireEvent.click(screen.getByRole("button", { name: /^Queue:/ }));
    await flush();
    expect(screen.queryByRole("button", { name: "Run “job b” next" })).toBeNull();
  });

  it("says in the server's words why it was refused, and reads the queue again", async () => {
    const { calls } = await open(["a", "b"], { refuse: { "run-next": { status: 409, body: { detail: "This job has already started or finished, so it can no longer be moved.", code: "not_movable" } } } });
    const before = gets(calls);
    fireEvent.click(screen.getByRole("button", { name: "Run “job b” next" }));
    await flush();
    expect(screen.getByRole("alert").textContent).toBe("This job has already started or finished, so it can no longer be moved.");
    expect(gets(calls)).toBeGreaterThan(before);
    expect(titles()).toEqual(["job a", "job b"]);  // what the server has, not what was just shown
  });
});

describe("Group by model (criteria 507 to 509)", () => {
  it("is off with fewer than two waiting jobs, where there is nothing to group", async () => {
    await open(["a"]);
    expect(action("group")?.disabled).toBe(true);
  });

  it("sends the request, says what it did, and offers a way back", async () => {
    const { calls } = await open(["a", "b", "c"], { groupTo: ["b", "a", "c"], groupedBefore: 3, groupedAfter: 1 });
    expect(action("undo-group")).toBeNull();
    await press("group");
    expect(posts(calls, "group")).toHaveLength(1);
    expect(titles()).toEqual(["job b", "job a", "job c"]);
    expect(Array.from(document.querySelectorAll("[role='status']"), (el) => el.textContent)).toContain("Grouped by model: 3 model changes became 1 model change.");
    expect(action("undo-group")).not.toBeNull();
  });

  it("puts the order back, exactly as it was, when the way back is pressed, and the button goes", async () => {
    const { calls, now } = await open(["a", "b", "c"], { groupTo: ["c", "a", "b"] });
    await press("group");
    expect(now()).toEqual(["c", "a", "b"]);
    await press("undo-group");
    expect(posts(calls, "order").map(bodyOf)).toEqual([{ ids: ["a", "b", "c"] }]);
    expect(titles()).toEqual(["job a", "job b", "job c"]);
    expect(action("undo-group")).toBeNull();
  });

  it("offers no way back when nothing was changed, and says it was already grouped", async () => {
    await open(["a", "b"], { groupedBefore: 1, groupedAfter: 1 });
    await press("group");
    expect(action("undo-group")).toBeNull();
    expect(Array.from(document.querySelectorAll("[role='status']"), (el) => el.textContent)).toContain("Already grouped: 1 model change.");
  });

  it("says in the server's words that the queue changed, when the way back is refused", async () => {
    const { calls } = await open(["a", "b", "c"], { groupTo: ["b", "a", "c"], refuse: { order: { status: 409, body: { detail: "The queue has changed since you looked: a job arrived, started or was canceled. Look again.", code: "queue_changed" } } } });
    await press("group");
    await press("undo-group");
    expect(screen.getByRole("alert").textContent).toContain("The queue has changed since you looked");
    expect(posts(calls, "order")).toHaveLength(1);
    expect(action("undo-group")).toBeNull();  // it is not offered twice: the queue has to be looked at again first
  });

  it("does not press twice while it is working", async () => {
    let release: (() => void) | undefined;
    server((call) => {
      if (call.url === "/api/queue/group") return new Promise((resolve) => { release = () => resolve({ body: { ...listing(["a", "b"]), grouped: { changed: false, before: 1, after: 1, previous_order: ["a", "b"] } } }); });
      return { body: listing(["a", "b"]) };
    });
    render(<QueueMenu status={statusWith(["a", "b"])} />);
    fireEvent.click(screen.getByRole("button", { name: /^Queue:/ }));
    await flush();
    fireEvent.click(action("group")!);
    await flush();
    expect(action("group")?.disabled).toBe(true);
    expect(action("pause")?.disabled).toBe(true);
    release?.();
    await flush();
    expect(action("group")?.disabled).toBe(false);
  });
});
