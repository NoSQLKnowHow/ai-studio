import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ImageModelNamesContext } from "./ImageModelNamesContext";
import { OptionsDrawer } from "./components/OptionsDrawer";
import { PromptBar } from "./components/PromptBar";
import { RunCard } from "./components/RunCard";
import { capsForModel, chosenModel, comparisonModels, guidanceAlwaysOn, modelSummary, modelsOf, OWN_MODEL, usualGuidance } from "./imagemodels";
import { buildRequest, changeModel, defaultOptions, draftRequest, largerRequest, optionsFromRun, resolveSize, retryRequest, sanitizeOptions, summarize, type Options } from "./options";
import { CAPS, imageModels, makeRun } from "./testdata";
import type { Capabilities } from "./types";

// More than one image model on the Images tab (DESIGN.md §52.6, criteria 597 to 616). What these protect, in a person's terms:
//   - **the form is the chosen model's**: its sizes are on its own grid, its steps are its usual number, its guidance is its own, and a model that cannot edit takes Edit away with it, so the
//     page can never offer a size or a setting that the server will refuse;
//   - **the studio's own model is untouched**: a run of it is the request it always was (it never names a model), and every number it had is still there;
//   - **a run remembers its model**: Retry, Regenerate larger and Reuse go back to the model that made it, and its card says which;
//   - **a model that cannot run is shown with its reason and cannot be chosen**, and a saved choice of a model that has gone is quietly the studio's own;
//   - **Try every model** is offered only when there is more than one to try.

afterEach(cleanup);

const CAPS_M: Capabilities = { ...CAPS, image_models: imageModels() };
const own = (over: Partial<Options> = {}): Options => ({ ...defaultOptions(CAPS_M), ...over });
const z = (over: Partial<Options> = {}): Options => ({ ...changeModel(own(), "z-image", CAPS_M), ...over }); // (Z-Image chosen, then whatever the test changes, as the person would after choosing it)
const unavailable = (id: string): Capabilities => ({ ...CAPS, image_models: imageModels({ [id]: { available: false, state: "failed", reason: "diffusers 0.40 does not have ZImagePipeline.", hint: "Put a newer diffusers in STUDIO_IMAGE_LIBS." } }) });

// ---------------------------------------------------------------- the capabilities fitted to a model
describe("capsForModel", () => {
  it("is the server's own capabilities for the studio's own model, for no model, for a model that is not listed and for one that cannot run", () => {
    expect(capsForModel(CAPS_M, OWN_MODEL)).toBe(CAPS_M);
    expect(capsForModel(CAPS_M, undefined)).toBe(CAPS_M);
    expect(capsForModel(CAPS_M, "qwen-image-2.1")).toBe(CAPS_M); // (the studio's own is never "chosen": it is what the capabilities already are)
    expect(capsForModel(CAPS_M, "flux-9")).toBe(CAPS_M);
    expect(capsForModel(unavailable("z-image"), "z-image").aspect_ratios["16:9"]).toEqual([2752, 1536]);
  });

  it("puts the model's sizes, steps and guidance where the studio's own were", () => {
    const caps = capsForModel(CAPS_M, "z-image");
    expect(caps.chosen_model?.name).toBe("Z-Image");
    expect(caps.aspect_ratios["16:9"]).toEqual([2048, 1152]);
    expect(caps.defaults).toMatchObject({ aspect_ratio: "16:9", width: 2048, height: 1152, steps: 40, transparent: false });
    expect(caps.limits.size).toEqual({ min: 512, max: 2560, multiple: 16, max_pixels: 4_200_000 });
    expect(caps.limits.steps).toEqual({ min: 10, max: 100 });
    expect(caps.limits.cfg_scale).toEqual({ min: 0, max: 10 });
    expect(caps.model).toBe("fake-z-image");
  });

  it("takes Edit away when the model cannot edit, and a transparent background with it, and leaves the other tabs' modes", () => {
    const caps = capsForModel(CAPS_M, "z-image");
    expect(caps.modes).toEqual(["generate", "music", "vector"]);
    expect(caps.supports).toMatchObject({ edit: false, multi_image: false, transparent: false, negative_prompt: true, cfg_scale: true });
    expect(CAPS_M.modes).toContain("edit"); // (the server's own are not changed)
  });

  it("is fitted from the server's capabilities, whatever it is given: never twice, and the way back to the studio's own model is always there", () => {
    const fitted = capsForModel(CAPS_M, "z-image");
    expect(capsForModel(fitted, "ernie-image").limits.size.multiple).toBe(16);
    expect(capsForModel(fitted, "ernie-image").limits.size.max_pixels).toBe(1_100_000); // not Z-Image's
    expect(capsForModel(fitted, OWN_MODEL)).toBe(CAPS_M);
    expect(modelsOf(fitted).map((m) => m.id)).toEqual(["qwen-image-2.1", "z-image", "ernie-image"]);
  });

  it("gives a model without a guidance setting no guidance control", () => {
    const caps = capsForModel({ ...CAPS, image_models: { ...imageModels(), models: imageModels().models.map((m) => (m.id === "z-image" ? { ...m, guidance: null, negative_prompt: false } : m)) } }, "z-image");
    expect(caps.supports.cfg_scale).toBe(false);
    expect(caps.supports.negative_prompt).toBe(false);
  });

  it("knows which models can be chosen and which cannot", () => {
    expect(chosenModel(CAPS_M, "z-image")?.id).toBe("z-image");
    expect(chosenModel(CAPS_M, "qwen-image-2.1")).toBeUndefined();
    expect(chosenModel(CAPS_M, "")).toBeUndefined();
    expect(chosenModel(unavailable("z-image"), "z-image")).toBeUndefined();
    expect(chosenModel(CAPS, "z-image")).toBeUndefined(); // a server of before 1.32 lists none
    expect(modelsOf(CAPS)).toEqual([]);
  });

  it("says what guidance a model starts from and whether it is always on", () => {
    expect(usualGuidance(capsForModel(CAPS_M, "ernie-image"), 4)).toBe(4);
    expect(usualGuidance(CAPS_M, 7)).toBe(7);
    expect(guidanceAlwaysOn(capsForModel(CAPS_M, "z-image"))).toBe(true);
    expect(guidanceAlwaysOn(CAPS_M)).toBe(false);
  });

  it("names a model that cannot run by the reason the server gave, and one still being checked as being checked", () => {
    const [, bad] = unavailable("z-image").image_models!.models;
    expect(modelSummary(bad)).toBe("diffusers 0.40 does not have ZImagePipeline.");
    expect(modelSummary({ ...bad, state: "running" })).toBe("Being checked…");
    expect(modelSummary(modelsOf(CAPS_M)[1])).toBe("Z-Image: Apache-2.0.");
    expect(modelSummary({ ...modelsOf(CAPS_M)[1], gated: true })).toContain("The files are gated");
  });

  it("offers every model that can run to a comparison", () => {
    expect(comparisonModels(CAPS_M).map((m) => m.id)).toEqual(["qwen-image-2.1", "z-image", "ernie-image"]);
    expect(comparisonModels(unavailable("z-image")).map((m) => m.id)).toEqual(["qwen-image-2.1", "ernie-image"]);
    expect(comparisonModels(CAPS).length).toBe(0);
  });
});

// ---------------------------------------------------------------- the options
describe("choosing a model", () => {
  it("starts again from the model's own defaults and keeps what belongs to the person", () => {
    const before = own({ aspect: "3:2", steps: 25, guidance: 3, seedLocked: true, seed: 99, numImages: 3, negativePrompt: "blur", scale: 50 });
    const next = changeModel(before, "ernie-image", CAPS_M);
    expect(next).toMatchObject({ imageModel: "ernie-image", aspect: "16:9", steps: 50, guidance: null, seedLocked: true, seed: 99, numImages: 3, negativePrompt: "blur", scale: 50, transparent: false });
    expect(changeModel(next, OWN_MODEL, CAPS_M)).toMatchObject({ imageModel: "", aspect: "16:9", steps: 40 });
  });

  it("goes back to Generate when the model cannot edit, and a transparent background is dropped", () => {
    const next = changeModel(own({ mode: "edit", transparent: true }), "z-image", CAPS_M);
    expect(next.mode).toBe("generate");
    expect(next.transparent).toBe(false);
    expect(changeModel(own({ mode: "edit" }), OWN_MODEL, CAPS_M).mode).toBe("edit"); // (the studio's own can)
  });

  it("clears negative words a model does not take", () => {
    const caps: Capabilities = { ...CAPS, image_models: { ...imageModels(), models: imageModels().models.map((m) => (m.id === "z-image" ? { ...m, negative_prompt: false } : m)) } };
    expect(changeModel(own({ negativePrompt: "blur" }), "z-image", caps).negativePrompt).toBe("");
  });

  it("holds every number to the model's limits when saved options are read back", () => {
    const saved = { ...own(), imageModel: "z-image", steps: 5, customWidth: 1000, aspect: "custom", mode: "generate" };
    const { options, repaired } = sanitizeOptions(saved, CAPS_M);
    expect(options.imageModel).toBe("z-image");
    expect(options.steps).toBe(40); // 5 is below Z-Image's 10, and the model's usual number takes its place
    expect(options.customWidth).toBe(2048); // 1000 is not on Z-Image's grid of 16
    expect(repaired).toBe(true);
    expect(sanitizeOptions({ ...saved, steps: 12, customWidth: 1008, customHeight: 1008 }, CAPS_M).options).toMatchObject({ steps: 12, customWidth: 1008, customHeight: 1008 }); // 1008 is
  });

  it("makes a saved model that has gone the studio's own, without calling it a repair", () => {
    const { options, repaired } = sanitizeOptions({ ...own(), imageModel: "z-image" }, unavailable("z-image"));
    expect(options.imageModel).toBe("");
    expect(repaired).toBe(false);
    expect(sanitizeOptions({ ...own(), imageModel: "flux-9" }, CAPS_M).options.imageModel).toBe("");
    expect(sanitizeOptions({ ...own(), imageModel: 7 }, CAPS_M).options.imageModel).toBe("");
  });

  it("reads Edit back as the studio's own model's whatever the saved model is", () => {
    expect(sanitizeOptions({ ...own(), imageModel: "z-image", mode: "edit" }, CAPS_M).options).toMatchObject({ imageModel: "z-image", mode: "generate" });
  });

  it("starts the form on the fitted capabilities' model", () => {
    expect(defaultOptions(capsForModel(CAPS_M, "z-image"))).toMatchObject({ imageModel: "z-image", steps: 40, customWidth: 2048, customHeight: 1152 });
    expect(defaultOptions(CAPS_M).imageModel).toBe("");
  });
});

// ---------------------------------------------------------------- the requests
describe("the requests", () => {
  it("never name the studio's own model: a run of it is the request it always was", () => {
    const body = buildRequest("a lighthouse", own(), CAPS_M);
    expect(body.options).not.toHaveProperty("image_model");
    expect(draftRequest("a lighthouse", own(), CAPS_M).options).not.toHaveProperty("image_model");
    expect(body.options.width).toBe(2752);
  });

  it("name another model, at that model's own size and steps", () => {
    const caps = capsForModel(CAPS_M, "z-image");
    const body = buildRequest("a lighthouse", z(), caps);
    expect(body.options).toMatchObject({ image_model: "z-image", width: 2048, height: 1152, steps: 40, cfg_scale: null });
    expect(buildRequest("x", z({ aspect: "1:1" }), caps).options).toMatchObject({ width: 1536, height: 1536 });
  });

  it("scale a size to the model's grid, not Qwen's", () => {
    const caps = capsForModel(CAPS_M, "z-image");
    expect(resolveSize(z({ scale: 50 }), caps)).toEqual({ width: 1024, height: 576 }); // 576 is on Z-Image's grid of 16 (and not on Qwen's 32 only by luck of 16:9)
    expect(resolveSize(z({ aspect: "4:3", scale: 75 }), caps)).toEqual({ width: 1344, height: 1008 }); // 1008 is a multiple of 16 and not of 32
    expect(resolveSize({ ...own({ aspect: "4:3", scale: 75 }) }, CAPS_M)).toEqual({ width: 1792, height: 1344 });
  });

  it("name the model in a draft, so that the quick try is of the model that will make the picture", () => {
    const body = draftRequest("a lighthouse", z(), capsForModel(CAPS_M, "z-image"));
    expect(body.options).toMatchObject({ image_model: "z-image", draft: true });
    expect(Math.max(body.options.width!, body.options.height!)).toBeLessThanOrEqual(512);
  });

  it("are the same again on Retry, and Regenerate larger is made by the model that made the small one", () => {
    const run = makeRun({ options: { ...makeRun().options, image_model: "z-image", width: 512, height: 288, full: { width: 2048, height: 1152, steps: 40 }, draft: true } });
    expect(retryRequest(run).options.image_model).toBe("z-image");
    expect(largerRequest(run)?.options.image_model).toBe("z-image");
    const plain = makeRun({ options: { ...makeRun().options, full: { width: 4096, height: 2048, steps: 40 }, width: 1024, height: 512 } });
    expect(retryRequest(plain).options).not.toHaveProperty("image_model"); // a run of the studio's own says nothing
    expect(largerRequest(plain)?.options).not.toHaveProperty("image_model");
  });

  it("are refused by nothing the page can build: every size is on the chosen model's grid", () => {
    for (const id of ["z-image", "ernie-image"]) {
      const caps = capsForModel(CAPS_M, id);
      for (const aspect of Object.keys(caps.aspect_ratios)) {
        for (const scale of [100, 75, 50] as const) {
          const body = buildRequest("x", changeModel({ ...own(), aspect, scale }, id, CAPS_M), caps);
          const { multiple, max_pixels } = caps.limits.size;
          expect(body.options.width! % multiple, `${id} ${aspect} ${scale}`).toBe(0);
          expect(body.options.height! % multiple, `${id} ${aspect} ${scale}`).toBe(0);
          expect(body.options.width! * body.options.height!).toBeLessThanOrEqual(max_pixels);
        }
      }
    }
  });
});

describe("Reuse", () => {
  it("goes back to the model that made the run, with its size read against that model's presets", () => {
    const run = makeRun({ options: { ...makeRun().options, image_model: "ernie-image", width: 1376, height: 768, steps: 50, seed: 5 } });
    const reused = optionsFromRun(run, CAPS_M, own());
    expect(reused).toMatchObject({ imageModel: "ernie-image", aspect: "16:9", scale: 100, steps: 50, seedLocked: true, seed: 5 });
  });

  it("goes back to the studio's own model from a run of another one", () => {
    const run = makeRun({ options: { ...makeRun().options, width: 2752, height: 1536 } });
    expect(optionsFromRun(run, capsForModel(CAPS_M, "z-image"), z())).toMatchObject({ imageModel: "", aspect: "16:9", steps: 40 });
  });

  it("reads a run of a model that is gone as the studio's own, never as a broken form", () => {
    const run = makeRun({ options: { ...makeRun().options, image_model: "flux-9", width: 1111, height: 777, steps: 400 } });
    const reused = optionsFromRun(run, CAPS_M, own());
    expect(reused.imageModel).toBe("");
    expect(reused.steps).toBeLessThanOrEqual(100);
  });

  it("keeps an Edit with the studio's own model", () => {
    const run = makeRun({ mode: "edit", options: { ...makeRun().options, width: null, height: null, resolution: 1024 } });
    expect(optionsFromRun(run, capsForModel(CAPS_M, "z-image"), z())).toMatchObject({ imageModel: "", mode: "edit" });
  });
});

describe("the one line of options", () => {
  it("says the model's size and steps", () => {
    expect(summarize(z(), capsForModel(CAPS_M, "z-image"))).toBe("2048×1152 · 40 steps · random seed");
  });
});

// ---------------------------------------------------------------- the drawer
function drawer(caps: Capabilities, options: Options, extra: Partial<Parameters<typeof OptionsDrawer>[0]> = {}) {
  const onChange = vi.fn();
  const onModel = vi.fn();
  const onLookAgain = vi.fn();
  render(<OptionsDrawer open onOpenChange={() => undefined} caps={capsForModel(caps, options.imageModel)} options={options} trayCount={0} hasAlphaInput={false} onChange={onChange} onReset={() => undefined}
    onModel={onModel} onLookAgain={onLookAgain} {...extra} />);
  return { onChange, onModel, onLookAgain };
}

describe("the Options drawer", () => {
  it("offers the models, the studio's own first and marked, with the chosen one checked", () => {
    drawer(CAPS_M, z());
    const group = screen.getByRole("radiogroup", { name: "Image model" });
    const radios = within(group).getAllByRole("radio");
    expect(radios.map((radio) => radio.getAttribute("data-model"))).toEqual(["qwen-image-2.1", "z-image", "ernie-image"]);
    expect(radios.map((radio) => radio.getAttribute("aria-checked"))).toEqual(["false", "true", "false"]);
    expect(within(radios[0]).getByText(/studio's own/)).toBeTruthy();
    expect(within(radios[1]).getByText("Z-Image: Apache-2.0.")).toBeTruthy();
  });

  it("chooses a model when it is pressed, and the studio's own with the empty name", () => {
    const { onModel } = drawer(CAPS_M, own());
    fireEvent.click(screen.getByRole("radio", { name: /ERNIE-Image/ }));
    expect(onModel).toHaveBeenLastCalledWith("ernie-image");
    cleanup();
    const second = drawer(CAPS_M, z());
    fireEvent.click(screen.getByRole("radio", { name: /Qwen-Image 2.1/ }));
    expect(second.onModel).toHaveBeenLastCalledWith("");
  });

  it("shows a model that cannot run, greyed, with the server's reason and hint, and does not let it be chosen", () => {
    const { onModel } = drawer(unavailable("z-image"), own());
    const radio = screen.getByRole("radio", { name: /Z-Image/ }) as HTMLButtonElement;
    expect(radio.disabled).toBe(true);
    expect(within(radio).getByText("diffusers 0.40 does not have ZImagePipeline.")).toBeTruthy();
    expect(within(radio).getByText("Put a newer diffusers in STUDIO_IMAGE_LIBS.")).toBeTruthy();
    fireEvent.click(radio);
    expect(onModel).not.toHaveBeenCalled();
  });

  it("lists the manifests that could not be used, each with why", () => {
    const caps: Capabilities = { ...CAPS, image_models: { ...imageModels(), problems: [{ file: "yours/oops.json", message: 'yours/oops.json: in "steps", "min" is missing.' }] } };
    drawer(caps, own());
    expect(within(screen.getByRole("alert", { name: "Model files that could not be used" })).getByText(/oops\.json: in "steps"/)).toBeTruthy();
  });

  it("says where a model is added and looks again when asked", () => {
    const { onLookAgain } = drawer(CAPS_M, own());
    expect(screen.getByText("/data/image-models")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Look again" }));
    expect(onLookAgain).toHaveBeenCalledTimes(1);
    cleanup();
    drawer(CAPS_M, own(), { lookingAgain: true });
    expect((screen.getByRole("button", { name: "Looking…" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("has no choice to make when there is one model, or none listed, and none while editing", () => {
    drawer(CAPS, own());
    expect(screen.queryByRole("radiogroup", { name: "Image model" })).toBeNull();
    cleanup();
    drawer({ ...CAPS, image_models: { ...imageModels(), models: imageModels().models.slice(0, 1) } }, own());
    expect(screen.queryByRole("radiogroup", { name: "Image model" })).toBeNull();
    cleanup();
    drawer(CAPS_M, own({ mode: "edit" }));
    expect(screen.queryByRole("radiogroup", { name: "Image model" })).toBeNull();
  });

  it("shows the chosen model's limits in the form: its presets, its steps and its guidance", () => {
    drawer(CAPS_M, z({ aspect: "custom" }));
    expect(screen.getByRole("radio", { name: "16:9, 2048 by 1152" })).toBeTruthy();
    expect(screen.queryByRole("radio", { name: /2752/ })).toBeNull(); // (Qwen's preset is not offered)
    const steps = document.querySelector("#steps") as HTMLInputElement;
    expect([steps.min, steps.max, steps.value]).toEqual(["10", "100", "40"]);
    expect(screen.getByText("Z-Image is usually run at 40 steps. Fewer steps are faster but rougher.")).toBeTruthy();
    expect(screen.getByText(/Multiples of 16, up to 4\.2 MP/)).toBeTruthy();
    expect(screen.getByLabelText("Set the guidance myself")).toBeTruthy();
    expect(screen.getByText(/Z-Image always uses guidance: 4 unless you set it here/)).toBeTruthy();
    expect(screen.queryByRole("switch", { name: /Transparent/ })).toBeNull(); // the studio's own model's alone
  });

  it("starts the guidance at the model's usual and keeps the studio's own wording for the studio's own model", () => {
    const { onChange } = drawer(CAPS_M, z());
    fireEvent.click(screen.getByLabelText("Set the guidance myself"));
    expect(onChange).toHaveBeenLastCalledWith(expect.objectContaining({ guidance: 4 }));
    cleanup();
    drawer(CAPS_M, own());
    expect(screen.getByLabelText("Use guidance (CFG)")).toBeTruthy();
    expect(screen.getByText("Qwen recommends 40. Fewer steps are faster but rougher.")).toBeTruthy();
    expect(screen.getByRole("switch", { name: /Transparent/ })).toBeTruthy();
  });
});

// ---------------------------------------------------------------- the prompt bar and the card
function promptBar(caps: Capabilities, options: Options, onTryEvery = vi.fn(), over: Record<string, unknown> = {}) {
  render(<PromptBar caps={capsForModel(caps, options.imageModel)} options={options} prompt="a lighthouse" submitting={false} problem={null} tray={null} blockReason={null} starterAvailable={false}
    onFiles={() => undefined} onStarter={() => undefined} onPromptFocus={() => undefined} onPrompt={() => undefined} onMode={() => undefined} onScale={() => undefined} onOpenOptions={() => undefined}
    onSubmit={() => undefined} onDraft={() => undefined} onTryEvery={onTryEvery} {...over} />);
  return onTryEvery;
}

describe("Try every model", () => {
  it("is a button when more than one model can run, and sends the request when pressed", () => {
    const onTryEvery = promptBar(CAPS_M, own());
    fireEvent.click(screen.getByRole("button", { name: "Try every model" }));
    expect(onTryEvery).toHaveBeenCalledTimes(1);
  });

  it("is not there with one model that can run, with a server that has none, or while editing", () => {
    promptBar({ ...CAPS, image_models: { ...imageModels({ "z-image": { available: false }, "ernie-image": { available: false } }) } }, own());
    expect(screen.queryByRole("button", { name: "Try every model" })).toBeNull();
    cleanup();
    promptBar(CAPS, own());
    expect(screen.queryByRole("button", { name: "Try every model" })).toBeNull();
    cleanup();
    promptBar(CAPS_M, own({ mode: "edit" }));
    expect(screen.queryByRole("button", { name: "Try every model" })).toBeNull();
  });

  it("says why Edit is greyed when the model chosen cannot edit, and not when it is the pipeline that cannot", () => {
    promptBar(CAPS_M, z());
    const edit = screen.getByRole("radio", { name: "Edit" }) as HTMLButtonElement;
    expect(edit.disabled).toBe(true);
    expect(edit.title).toBe("Z-Image makes pictures from words only. Choose Qwen-Image 2.1 in Options to edit pictures.");
    cleanup();
    promptBar({ ...CAPS, modes: ["generate"] }, own());
    expect((screen.getByRole("radio", { name: "Edit" }) as HTMLButtonElement).title).toBe("Editing isn't available: the loaded pipeline can't edit images.");
  });

  it("waits for the words, and shows that it is sending", () => {
    promptBar(CAPS_M, own(), vi.fn(), { prompt: "   " });
    expect((screen.getByRole("button", { name: "Try every model" }) as HTMLButtonElement).disabled).toBe(true);
    cleanup();
    promptBar(CAPS_M, own(), vi.fn(), { tryingEvery: true });
    expect((screen.getByRole("button", { name: "Sending…", hidden: false }) as HTMLButtonElement).disabled).toBe(true);
  });
});

describe("a run's card", () => {
  const props = { now: Date.now(), workerState: "ready" as const, worker: null, canEdit: true, making4k: new Set<string>(), enlarging: new Set<string>(), enlargeWaiting: new Set<string>(), transient: false, viewScope: "kept" as const, projects: { projects: [], nameMax: 60, onFile: () => undefined, onUnfile: () => undefined, onCreate: async () => null },
    upscaler: null, onReuse: () => undefined, onRegenerateLarger: () => undefined, onMake4K: () => undefined, onEnlarge: () => undefined, onEditThis: () => undefined, canAnimate: false,
    onAnimateThis: () => undefined, onRetry: () => undefined, onCancel: () => undefined, onToggleKeep: () => undefined, onRestore: () => undefined, onDelete: () => undefined, onCopy: () => undefined,
    onOpenImage: () => undefined };

  it("says which model made it when it was not the studio's own, by the model's name", () => {
    const run = makeRun({ options: { ...makeRun().options, image_model: "z-image" } });
    render(<ImageModelNamesContext.Provider value={{ "z-image": "Z-Image" }}><RunCard run={run} {...props} /></ImageModelNamesContext.Provider>);
    const chip = document.querySelector('[data-chip="image-model"]')!;
    expect(chip.textContent).toBe("Z-Image");
    expect(chip.getAttribute("title")).toContain("not the studio's own model");
  });

  it("says the id when the name is not known, as for a model that has since been removed", () => {
    const run = makeRun({ options: { ...makeRun().options, image_model: "flux-9" } });
    render(<RunCard run={run} {...props} />);
    expect(document.querySelector('[data-chip="image-model"]')!.textContent).toBe("flux-9");
  });

  it("has no chip for a run of the studio's own model, which is every run made before 1.32", () => {
    render(<RunCard run={makeRun()} {...props} />);
    expect(document.querySelector('[data-chip="image-model"]')).toBeNull();
  });
});
