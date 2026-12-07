// The image models the Images tab can use (DESIGN.md §52): which are on offer, and the form's limits for the one that is chosen.
//
// The page never kept a number of its own for the image model: every limit it shows (the sizes, the steps, the guidance) it reads from the capabilities, and every function that checks or builds
// a request takes `caps`. So choosing another model needs no change to any of them: this file makes a copy of the capabilities in which the model's numbers stand where Qwen-Image 2.1's
// were (`capsForModel`), and the page passes that copy to everything. The server checks every request against the same numbers, so the two cannot disagree.

import type { Capabilities, ImageModelInfo } from "./types";

/** `Options.imageModel` for the studio's own model, Qwen-Image 2.1: it is never named in a request, so every run of it is what it was before 1.32. */
export const OWN_MODEL = "";

/** The models on offer (the studio's own first), or none when the server is from before 1.32. */
export function modelsOf(caps: Capabilities): ImageModelInfo[] {
  return (caps.base ?? caps).image_models?.models ?? [];
}

/** The model with this id if it can be chosen (it is listed and its start-up check passed here), and is not the studio's own; undefined for anything else, which is the studio's own. A saved
 *  choice of a model that has since been removed, or that no longer runs, is therefore the studio's own: it never stops the page from starting. */
export function chosenModel(caps: Capabilities, id: string | null | undefined): ImageModelInfo | undefined {
  if (!id) return undefined;
  const found = modelsOf(caps).find((model) => model.id === id);
  return found && found.available && !found.default ? found : undefined;
}

/** The capabilities fitted to the model `id`: the server's own, whatever was passed (so a copy is never fitted twice and nothing is lost), with the model's sizes, steps, guidance and abilities
 *  where the studio's own model's were. The studio's own model (and anything that is not a model one can choose) gets the server's capabilities as they are. Edit leaves the modes when the model
 *  cannot edit, so the tab, the tray and every Edit-only control go with it; a model that has no guidance setting has no guidance control; `chosen_model` says which was fitted. */
export function capsForModel(caps: Capabilities, id: string | null | undefined): Capabilities {
  const base = caps.base ?? caps;
  const model = chosenModel(base, id);
  if (!model) return base;
  const [width, height] = model.aspect_ratios[model.default_aspect];
  return {
    ...base,
    base,
    chosen_model: model,
    model: model.model,
    modes: base.modes.filter((mode) => mode !== "edit" || model.edit),
    supports: { ...base.supports, negative_prompt: model.negative_prompt, cfg_scale: model.guidance !== null, transparent: model.transparent, edit: model.edit, multi_image: model.edit },
    aspect_ratios: model.aspect_ratios,
    defaults: { ...base.defaults, aspect_ratio: model.default_aspect, width, height, steps: model.steps.default, transparent: false },
    limits: {
      ...base.limits,
      steps: { min: model.steps.min, max: model.steps.max },
      cfg_scale: model.guidance ? { min: model.guidance.min, max: model.guidance.max } : { min: 0, max: 0 },
      size: { ...model.size },
    },
  };
}

/** The guidance a model uses when the person does not set one, for the control to start from: the manifest's, or the page's own 4 for the studio's own model. */
export function usualGuidance(caps: Capabilities, own: number): number {
  return caps.chosen_model?.guidance?.default ?? own;
}

/** Whether a model uses its guidance whether or not the person sets it (every model but the studio's own: Qwen-Image 2.1 is meant to run with none). The control then says "set it myself", not "use it". */
export function guidanceAlwaysOn(caps: Capabilities): boolean {
  return caps.chosen_model !== undefined && caps.chosen_model.guidance !== null;
}

/** One line of what a person should know about a model before choosing it: its size on disk the first time, its licence in a sentence, and, if it cannot run here, why. */
export function modelSummary(model: ImageModelInfo): string {
  if (!model.available && model.state === "failed") return model.reason ?? "It cannot run on this machine.";
  if (!model.available) return "Being checked…";
  return `${model.licence}${model.gated ? " The files are gated: accept the terms on Hugging Face and give the studio your HF_TOKEN." : ""}`;
}

/** The models a comparison runs on: every one that can run here and makes pictures from words, the studio's own first. */
export function comparisonModels(caps: Capabilities): ImageModelInfo[] {
  return modelsOf(caps).filter((model) => model.available);
}
