import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { PromptBar } from "./components/PromptBar";
import { RunCard } from "./components/RunCard";
import { defaultOptions, type Options } from "./options";
import { LAB_RECIPES, recipeById } from "./photolab";
import { CAPS, makeRun } from "./testdata";
import type { ImageRun, RunInput } from "./types";

// The Photo lab on the page (DESIGN.md §55, criteria 648 to 651): the recipe picker in Edit and the Before / after button on an edit's card. What these protect, in a person's terms: **a recipe
// goes into the prompt box where it can be read and changed, with a note on where it belongs**; it is there in Edit and only there; and **Before / after is on a finished edit and nowhere else**.

afterEach(cleanup);

const editing: Options = { ...defaultOptions(CAPS), mode: "edit" };

function bar(options: Options = editing) {
  const onPrompt = vi.fn();
  render(<PromptBar caps={CAPS} options={options} prompt="" submitting={false} problem={null} tray={null} blockReason={null} starterAvailable onFiles={() => undefined} onStarter={() => undefined}
    onPromptFocus={() => undefined} onPrompt={onPrompt} onMode={() => undefined} onScale={() => undefined} onOpenOptions={() => undefined} onSubmit={() => undefined} onDraft={() => undefined} />);
  return onPrompt;
}

describe("the recipe picker", () => {
  it("lists every recipe under its group", () => {
    bar();
    const select = screen.getByLabelText("Photo lab") as HTMLSelectElement;
    expect(within(select).getAllByRole("option")).toHaveLength(LAB_RECIPES.length + 1); // (and the line that asks to choose)
    expect(within(select).getAllByRole("group").map((group) => group.getAttribute("label"))).toEqual(["Clean up", "Light and colour", "Portrait", "Look"]);
  });

  it("puts the recipe's words in the prompt, and says where it belongs", () => {
    const onPrompt = bar();
    fireEvent.change(screen.getByLabelText("Photo lab"), { target: { value: "dust" } });
    expect(onPrompt).toHaveBeenLastCalledWith(recipeById("dust")!.prompt);
    expect(screen.getByTestId("photo-lab-note").textContent).toMatch(/Mark the part first.*byte for byte/);
    fireEvent.change(screen.getByLabelText("Photo lab"), { target: { value: "warm" } });
    expect(onPrompt).toHaveBeenLastCalledWith(recipeById("warm")!.prompt);
    expect(screen.getByTestId("photo-lab-note").textContent).toMatch(/whole picture.*Before \/ after/);
  });

  it("sends nothing when no recipe is chosen", () => {
    const onPrompt = bar();
    fireEvent.change(screen.getByLabelText("Photo lab"), { target: { value: "" } });
    expect(onPrompt).not.toHaveBeenCalled();
    expect(screen.queryByTestId("photo-lab-note")).toBeNull();
  });

  it("is in Edit and not in Generate", () => {
    bar({ ...editing, mode: "generate" });
    expect(screen.queryByLabelText("Photo lab")).toBeNull();
  });
});

describe("the Before / after button", () => {
  const props = { now: Date.now(), workerState: "ready" as const, worker: null, canEdit: true, making4k: new Set<string>(), enlarging: new Set<string>(), enlargeWaiting: new Set<string>(), transient: false,
    viewScope: "kept" as const, projects: { projects: [], nameMax: 60, onFile: () => undefined, onUnfile: () => undefined, onCreate: async () => null }, upscaler: null, onReuse: () => undefined,
    onRegenerateLarger: () => undefined, onMake4K: () => undefined, onEnlarge: () => undefined, onEditThis: () => undefined, canAnimate: false, onAnimateThis: () => undefined, onRetry: () => undefined,
    onCancel: () => undefined, onToggleKeep: () => undefined, onRestore: () => undefined, onDelete: () => undefined, onCopy: () => undefined, onOpenImage: () => undefined };
  const picture = { id: "out1", idx: 0, seed: 1, width: 100, height: 100, has_alpha: false, url: "/api/images/out1", thumb_url: null, download_url: "" } as ImageRun["images"][number];
  const source = { position: 1, role: "reference", id: "in1", width: 100, height: 100, has_alpha: false, url: "/api/images/in1", thumb_url: null } as RunInput;

  it("is on a finished edit and opens the comparison when pressed", () => {
    const onBeforeAfter = vi.fn();
    render(<RunCard run={makeRun({ mode: "edit", inputs: [source], images: [picture] })} {...props} onBeforeAfter={onBeforeAfter} />);
    fireEvent.click(screen.getByRole("button", { name: /Before \/ after/ }));
    expect(onBeforeAfter).toHaveBeenCalledTimes(1);
  });

  it("is not on a Generate, an edit that is not done, or a card shown without the handler", () => {
    render(<RunCard run={makeRun({ images: [picture] })} {...props} onBeforeAfter={() => undefined} />);
    expect(screen.queryByRole("button", { name: /Before \/ after/ })).toBeNull();
    cleanup();
    render(<RunCard run={makeRun({ mode: "edit", status: "running", inputs: [source], images: [] })} {...props} onBeforeAfter={() => undefined} />);
    expect(screen.queryByRole("button", { name: /Before \/ after/ })).toBeNull();
    cleanup();
    render(<RunCard run={makeRun({ mode: "edit", inputs: [source], images: [picture] })} {...props} />);
    expect(screen.queryByRole("button", { name: /Before \/ after/ })).toBeNull();
  });
});
