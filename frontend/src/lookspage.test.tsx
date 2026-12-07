import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "./api";
import { LooksDialog } from "./components/LooksDialog";
import { OptionsDrawer } from "./components/OptionsDrawer";
import { RunCard } from "./components/RunCard";
import type { Look, LookLimits } from "./looks";
import { buildRequest, defaultOptions, draftRequest, largerRequest, optionsFromRun, retryRequest, sanitizeOptions, type Options } from "./options";
import { CAPS, makeRun } from "./testdata";

// Looks on the Images tab (DESIGN.md §53, criteria 621 to 629). What these protect, in a person's terms:
//   - **a look is named in a request exactly when one is chosen**, and Retry, Regenerate larger and Reuse go back to the look a run was made in;
//   - **the Look section of Options** shows what the look adds before anything is sent, and is not there when there is nothing to choose or an Edit is being made;
//   - **the dialog keeps a person's words safe**: a look is checked at its fields before it is sent (and the server's refusal is shown in its own words), a look just made is the one in use, one
//     that is deleted stops being in use, and the vision model's description is put in the boxes to be read and changed, never saved by itself.

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const ID = (n: number) => String(n).repeat(32).slice(0, 32);
const LIMITS: LookLimits = { max: 100, name_chars: 60, text_chars: 600, pictures: 4 };
const LOOK: Look = { id: ID(1), name: "Harbour noir", style: "grainy black and white", character: "an old keeper in a yellow coat", pictures: [ID(5)], created_at: "2026-12-07T00:00:00Z", updated_at: "2026-12-07T00:00:00Z" };
const own = (over: Partial<Options> = {}): Options => ({ ...defaultOptions(CAPS), ...over });

describe("the requests", () => {
  it("name no look unless one is chosen", () => {
    expect(buildRequest("a lighthouse", own(), CAPS).options).not.toHaveProperty("look_id");
    expect(draftRequest("a lighthouse", own(), CAPS).options).not.toHaveProperty("look_id");
  });

  it("name the look that is chosen, in a run and in a draft", () => {
    expect(buildRequest("a lighthouse", own({ lookId: ID(1) }), CAPS).options.look_id).toBe(ID(1));
    expect(draftRequest("a lighthouse", own({ lookId: ID(1) }), CAPS).options.look_id).toBe(ID(1));
  });

  it("go back to the look a run was made in on Retry and Regenerate larger, and say nothing for a run made without one", () => {
    const made = makeRun({ options: { ...makeRun().options, look: { id: ID(1), name: "Noir" }, width: 512, height: 288, full: { width: 2048, height: 1152, steps: 40 }, draft: true } });
    expect(retryRequest(made).options.look_id).toBe(ID(1));
    expect(largerRequest(made)?.options.look_id).toBe(ID(1));
    const plain = makeRun({ options: { ...makeRun().options, width: 512, height: 288, full: { width: 2048, height: 1152, steps: 40 } } });
    expect(retryRequest(plain).options).not.toHaveProperty("look_id");
    expect(largerRequest(plain)?.options).not.toHaveProperty("look_id");
  });

  it("are restored by Reuse, which brings the look back (and none for a run made without one)", () => {
    const made = makeRun({ options: { ...makeRun().options, look: { id: ID(1), name: "Noir" } } });
    expect(optionsFromRun(made, CAPS, own()).lookId).toBe(ID(1));
    expect(optionsFromRun(makeRun(), CAPS, own({ lookId: ID(2) })).lookId).toBe("");
  });

  it("are not made from a corrupt saved look", () => {
    expect(sanitizeOptions({ ...own(), lookId: 7 }, CAPS).options.lookId).toBe("");
    expect(sanitizeOptions({ ...own(), lookId: "x".repeat(40) }, CAPS).options.lookId).toBe("");
    expect(sanitizeOptions({ ...own(), lookId: ID(1) }, CAPS).options.lookId).toBe(ID(1));
  });
});

function drawer(options: Options, extra: Partial<Parameters<typeof OptionsDrawer>[0]> = {}) {
  const onChange = vi.fn();
  const onManageLooks = vi.fn();
  render(<OptionsDrawer open onOpenChange={() => undefined} caps={CAPS} options={options} trayCount={0} hasAlphaInput={false} onChange={onChange} onReset={() => undefined}
    looks={[LOOK]} onManageLooks={onManageLooks} {...extra} />);
  return { onChange, onManageLooks };
}

describe("the Look section of Options", () => {
  it("says what the look adds, and that no look sends the prompt as it was written", () => {
    drawer(own({ lookId: ID(1) }));
    expect(screen.getByTestId("look-adds-now").textContent).toBe("Adds to every prompt: An old keeper in a yellow coat. Grainy black and white.");
    cleanup();
    drawer(own());
    expect(screen.getByTestId("look-adds-now").textContent).toMatch(/^No look: the prompt is sent as you wrote it/);
  });

  it("chooses a look from a list, and none again", () => {
    const { onChange } = drawer(own());
    fireEvent.change(screen.getByRole("combobox", { name: "Look" }), { target: { value: ID(1) } });
    expect(onChange).toHaveBeenLastCalledWith(expect.objectContaining({ lookId: ID(1) }));
    cleanup();
    const second = drawer(own({ lookId: ID(1) }));
    fireEvent.change(screen.getByRole("combobox", { name: "Look" }), { target: { value: "" } });
    expect(second.onChange).toHaveBeenLastCalledWith(expect.objectContaining({ lookId: "" }));
  });

  it("shows a look that has gone as none, and opens the dialog from Manage looks", () => {
    const { onManageLooks } = drawer(own({ lookId: ID(9) }));
    expect((screen.getByRole("combobox", { name: "Look" }) as HTMLSelectElement).value).toBe("");
    fireEvent.click(screen.getByRole("button", { name: "Manage looks…" }));
    expect(onManageLooks).toHaveBeenCalledTimes(1);
  });

  it("is not there for a server that has no looks, or while an Edit is being made", () => {
    drawer(own(), { looks: undefined });
    expect(screen.queryByRole("combobox", { name: "Look" })).toBeNull();
    cleanup();
    drawer(own({ mode: "edit" }));
    expect(screen.queryByRole("combobox", { name: "Look" })).toBeNull();
  });
});

function dialog(over: Partial<Parameters<typeof LooksDialog>[0]> = {}) {
  const onChoose = vi.fn();
  const onChanged = vi.fn();
  const pictures = [1, 2, 3, 4, 5].map((n) => ({ id: ID(n), thumb_url: `/api/images/${ID(n)}/thumb`, label: `picture ${n}` }));
  render(<LooksDialog open onOpenChange={() => undefined} looks={[LOOK]} limits={LIMITS} chosenId="" onChoose={onChoose} onChanged={onChanged} pictures={pictures} canDescribe describeNote={null}
    thumbOf={(id) => `/api/images/${id}/thumb`} {...over} />);
  return { onChoose, onChanged };
}

describe("the Looks dialog", () => {
  beforeEach(() => undefined);

  it("lists the looks with what each adds, and says when there are none", () => {
    dialog();
    const row = screen.getByRole("list", { name: "Your looks" }).querySelector(`[data-look="${ID(1)}"]`) as HTMLElement;
    expect(within(row).getByText("Harbour noir")).toBeTruthy();
    expect(within(row).getByText("An old keeper in a yellow coat. Grainy black and white.")).toBeTruthy();
    expect(row.querySelectorAll("img")).toHaveLength(1);
    cleanup();
    dialog({ looks: [] });
    expect(screen.getByTestId("no-looks")).toBeTruthy();
  });

  it("uses a look, and stops using it", () => {
    const { onChoose } = dialog();
    fireEvent.click(screen.getByRole("button", { name: "Use" }));
    expect(onChoose).toHaveBeenLastCalledWith(ID(1));
    cleanup();
    const again = dialog({ chosenId: ID(1) });
    const inUse = screen.getByRole("button", { name: "In use" });
    expect(inUse.getAttribute("aria-pressed")).toBe("true");
    fireEvent.click(inUse);
    expect(again.onChoose).toHaveBeenLastCalledWith("");
  });

  it("deletes a look, un-chooses it if it was in use, and tells the page to read the list again", async () => {
    const deleted = vi.spyOn(api, "deleteLook").mockResolvedValue({ deleted: ID(1) });
    const { onChoose, onChanged } = dialog({ chosenId: ID(1) });
    fireEvent.click(screen.getByRole("button", { name: "Delete Harbour noir" }));
    await waitFor(() => expect(onChanged).toHaveBeenCalled());
    expect(deleted).toHaveBeenCalledWith(ID(1));
    expect(onChoose).toHaveBeenCalledWith("");
  });

  it("makes a look: checked at its fields first, then saved, and the new look is the one in use", async () => {
    const created = vi.spyOn(api, "createLook").mockResolvedValue({ ...LOOK, id: ID(2), name: "Dusk" });
    const { onChoose, onChanged } = dialog();
    fireEvent.click(screen.getByRole("button", { name: "New look" }));
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(screen.getByText("Give the look a name.")).toBeTruthy();
    expect(created).not.toHaveBeenCalled(); // (nothing is sent until the fields are right)
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Dusk" } });
    expect(screen.getByRole("button", { name: "Save" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(screen.getByText(/needs a style or a character/)).toBeTruthy();
    fireEvent.change(screen.getByLabelText(/^Style/), { target: { value: "low sun, long shadows" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(created).toHaveBeenCalledWith({ name: "Dusk", style: "low sun, long shadows", character: "", pictures: [] }));
    await waitFor(() => expect(onChoose).toHaveBeenCalledWith(ID(2)));
    expect(onChanged).toHaveBeenCalled();
  });

  it("chooses a look it has just made only after the page has read the list again", async () => {
    // the page un-chooses a look it cannot find in its list, so choosing before the list has the new look would lose it (found by the browser test)
    let readAgain: () => void = () => undefined;
    const events: string[] = [];
    vi.spyOn(api, "createLook").mockResolvedValue({ ...LOOK, id: ID(2), name: "Dusk" });
    const onChanged = vi.fn(() => new Promise<void>((resolve) => { events.push("list asked"); readAgain = () => { events.push("list read"); resolve(); }; }));
    const onChoose = vi.fn(() => { events.push("chosen"); });
    render(<LooksDialog open onOpenChange={() => undefined} looks={[LOOK]} limits={LIMITS} chosenId="" onChoose={onChoose} onChanged={onChanged} pictures={[]} canDescribe describeNote={null} thumbOf={(id) => id} />);
    fireEvent.click(screen.getByRole("button", { name: "New look" }));
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Dusk" } });
    fireEvent.change(screen.getByLabelText(/^Style/), { target: { value: "low sun" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(onChanged).toHaveBeenCalled());
    expect(onChoose).not.toHaveBeenCalled();
    await act(async () => { readAgain(); });
    await waitFor(() => expect(onChoose).toHaveBeenCalledWith(ID(2)));
    expect(events).toEqual(["list asked", "list read", "chosen"]);
  });

  it("shows what the look will add as it is written", () => {
    dialog();
    fireEvent.click(screen.getByRole("button", { name: "New look" }));
    expect(screen.getByTestId("look-adds").textContent).toBe("It adds to a prompt: (nothing yet)");
    fireEvent.change(screen.getByLabelText(/^Character/), { target: { value: "a small grey cat" } });
    fireEvent.change(screen.getByLabelText(/^Style/), { target: { value: "ink on paper" } });
    expect(screen.getByTestId("look-adds").textContent).toBe("It adds to a prompt: A small grey cat. Ink on paper.");
  });

  it("changes a look, keeping it, and does not choose it", async () => {
    const updated = vi.spyOn(api, "updateLook").mockResolvedValue(LOOK);
    const { onChoose } = dialog();
    fireEvent.click(screen.getByRole("button", { name: "Change Harbour noir" }));
    expect((screen.getByLabelText("Name") as HTMLInputElement).value).toBe("Harbour noir");
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Harbour" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(updated).toHaveBeenCalledWith(ID(1), expect.objectContaining({ name: "Harbour", pictures: [ID(5)] })));
    expect(onChoose).not.toHaveBeenCalled();
  });

  it("shows the server's refusal in its own words and stays open", async () => {
    vi.spyOn(api, "createLook").mockRejectedValue(new Error("You have 100 looks, which is as many as the studio keeps. Delete one first."));
    dialog();
    fireEvent.click(screen.getByRole("button", { name: "New look" }));
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "x" } });
    fireEvent.change(screen.getByLabelText(/^Style/), { target: { value: "y" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect((await screen.findByRole("alert")).textContent).toContain("Delete one first.");
    expect(screen.getByLabelText("Name")).toBeTruthy(); // (still the form, with what was typed)
  });

  it("picks up to four pictures, and describes the look from them into the boxes without saving", async () => {
    const described = vi.spyOn(api, "describeLook").mockResolvedValue({ style: "soft light", character: "a red fox" });
    const created = vi.spyOn(api, "createLook");
    dialog();
    fireEvent.click(screen.getByRole("button", { name: "New look" }));
    const describeButton = screen.getByRole("button", { name: "Describe from these pictures" }) as HTMLButtonElement;
    expect(describeButton.disabled).toBe(true); // (nothing picked)
    for (let n = 1; n <= 4; n += 1) fireEvent.click(screen.getByRole("button", { name: `picture ${n}` }));
    expect((screen.getByRole("button", { name: "picture 5" }) as HTMLButtonElement).disabled).toBe(true); // (no room for a fifth)
    expect(screen.getByText("Pictures that show it (4 of 4)")).toBeTruthy();
    fireEvent.click(describeButton);
    await waitFor(() => expect((screen.getByLabelText(/^Style/) as HTMLTextAreaElement).value).toBe("soft light"));
    expect(described).toHaveBeenCalledWith([ID(1), ID(2), ID(3), ID(4)]);
    expect((screen.getByLabelText(/^Character/) as HTMLTextAreaElement).value).toBe("a red fox");
    expect(created).not.toHaveBeenCalled(); // (looking saves nothing)
    fireEvent.click(screen.getByRole("button", { name: "picture 2" })); // taken out again
    expect(screen.getByText("Pictures that show it (3 of 4)")).toBeTruthy();
  });

  it("says why describing cannot be done when the Prompt builder is not set up", () => {
    dialog({ canDescribe: false, describeNote: "Describing a look needs the Prompt builder's Ollama (set STUDIO_OLLAMA_URL)." });
    fireEvent.click(screen.getByRole("button", { name: "New look" }));
    fireEvent.click(screen.getByRole("button", { name: "picture 1" }));
    expect((screen.getByRole("button", { name: "Describe from these pictures" }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText(/needs the Prompt builder's Ollama/)).toBeTruthy();
  });

  it("shows the vision model's own error and keeps what was typed", async () => {
    vi.spyOn(api, "describeLook").mockRejectedValue(new Error("Can't reach the Ollama server."));
    dialog();
    fireEvent.click(screen.getByRole("button", { name: "New look" }));
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Kept" } });
    fireEvent.click(screen.getByRole("button", { name: "picture 1" }));
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Describe from these pictures" })); });
    expect((await screen.findByRole("alert")).textContent).toBe("Can't reach the Ollama server.");
    expect((screen.getByLabelText("Name") as HTMLInputElement).value).toBe("Kept");
  });

  it("makes no more looks than the server allows", () => {
    dialog({ limits: { ...LIMITS, max: 1 } });
    expect((screen.getByRole("button", { name: "New look" }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText("You have 1 looks, which is as many as the studio keeps.")).toBeTruthy();
  });
});

describe("a run's card", () => {
  const props = { now: Date.now(), workerState: "ready" as const, worker: null, canEdit: true, making4k: new Set<string>(), enlarging: new Set<string>(), enlargeWaiting: new Set<string>(), transient: false,
    viewScope: "kept" as const, projects: { projects: [], nameMax: 60, onFile: () => undefined, onUnfile: () => undefined, onCreate: async () => null }, upscaler: null, onReuse: () => undefined,
    onRegenerateLarger: () => undefined, onMake4K: () => undefined, onEnlarge: () => undefined, onEditThis: () => undefined, canAnimate: false, onAnimateThis: () => undefined, onRetry: () => undefined,
    onCancel: () => undefined, onToggleKeep: () => undefined, onRestore: () => undefined, onDelete: () => undefined, onCopy: () => undefined, onOpenImage: () => undefined };

  it("says which look it was made in, and has no chip when it was made without one", () => {
    render(<RunCard run={makeRun({ options: { ...makeRun().options, look: { id: ID(1), name: "Harbour noir" } } })} {...props} />);
    const chip = document.querySelector('[data-chip="look"]')!;
    expect(chip.textContent).toBe("Look: Harbour noir");
    expect(chip.getAttribute("title")).toContain("its words were added to the prompt");
    cleanup();
    render(<RunCard run={makeRun()} {...props} />);
    expect(document.querySelector('[data-chip="look"]')).toBeNull();
  });
});
