// The Photo lab (DESIGN.md §55): recipes for the edits a photographer makes again and again, and the Before / after of an edit.
//
// A recipe is words for the Edit prompt, nothing more: choosing one puts them in the prompt box, where they can be read and changed, and the person presses Generate as for any edit. It
// brings no setting of its own and runs nothing by itself. What makes the Photo lab safe for a photograph is what was already there: **a local edit (§48, §49) puts the model's answer back
// over the original through the mask, so that everything outside the marked part is the original, byte for byte**, and a TIFF master (§49) is kept exactly as it came. So each recipe says
// whether it is meant for a marked part ("mark it first": the picture outside is then not touched) or for the whole picture (which the model redraws, so the result is a new picture of
// it, and the original is still there to compare with: Before / after).
//
// The recipes are written for an editing model that is told what to do in a sentence or two; each says what to change and, as important, what must stay as it is.

import type { BasketItem } from "./variations";
import type { ImageRun } from "./types";

export type LabWhere = "marked" | "whole";

export interface LabRecipe {
  id: string;
  name: string;
  group: "Clean up" | "Light and colour" | "Portrait" | "Look";
  where: LabWhere;
  prompt: string;
}

export const LAB_RECIPES: readonly LabRecipe[] = [
  { id: "dust", name: "Remove dust and sensor spots", group: "Clean up", where: "marked",
    prompt: "Remove the dust spots and small marks from the marked area, filling each with the texture of the sky or surface around it. Change nothing else." },
  { id: "distraction", name: "Remove a distraction", group: "Clean up", where: "marked",
    prompt: "Remove the marked object completely and fill the space with what would naturally be behind it, matching the light, the texture, the focus and the grain of the picture around it. Change nothing else." },
  { id: "sky", name: "Cleaner sky", group: "Clean up", where: "marked",
    prompt: "Clean up the marked sky: remove haze, sensor dust marks, wires and trails, keeping the clouds, the gradient and the colour of the light exactly as they are." },
  { id: "warm", name: "Warmer light", group: "Light and colour", where: "whole",
    prompt: "Make the light a little warmer, like the last hour before sunset. Keep the composition, the detail and the colours of the objects as they are." },
  { id: "cool", name: "Cooler, calmer light", group: "Light and colour", where: "whole",
    prompt: "Make the light a little cooler and calmer, like an overcast morning. Keep the composition, the detail and the colours of the objects as they are." },
  { id: "shadows", name: "Lift the shadows", group: "Light and colour", where: "whole",
    prompt: "Lift the shadows gently so that detail shows in the dark parts, without flattening the picture or brightening the highlights." },
  { id: "skin", name: "Retouch skin, naturally", group: "Portrait", where: "marked",
    prompt: "Gently even out the marked skin: soften blemishes and shine, but keep the pores, the texture and every feature exactly as they are. No smoothing, no plastic look." },
  { id: "eyes", name: "Brighten the eyes", group: "Portrait", where: "marked",
    prompt: "Brighten the marked eyes a little and add a natural catchlight, keeping their colour, shape and the look of the person exactly as they are." },
  { id: "bw", name: "Black and white, film-like", group: "Look", where: "whole",
    prompt: "Turn the picture into a black and white photograph with the tones and fine grain of fine-art film. Keep the composition and the detail." },
  { id: "film", name: "Soft film colour", group: "Look", where: "whole",
    prompt: "Give the picture the soft colour of a medium-format colour film: gentle contrast, slightly muted greens, warm highlights. Keep the composition and the detail." },
];

export const LAB_GROUPS = ["Clean up", "Light and colour", "Portrait", "Look"] as const;

/** What a person is told about where a recipe belongs, before pressing Generate. */
export function whereNote(recipe: LabRecipe): string {
  return recipe.where === "marked"
    ? "Mark the part first with the region button on the picture. Only that part is changed; everything else stays your original, byte for byte."
    : "This is for the whole picture, which the model redraws, so the result is a new picture of it. Your original stays as it is: use Before / after to compare.";
}

export const recipeById = (id: string): LabRecipe | undefined => LAB_RECIPES.find((recipe) => recipe.id === id);

/** The two pictures of a Before / after: the picture that was edited and what came out, as basket items for the compare view. Null for anything but a finished edit with a result and a picture to
 *  compare it with. The picture edited is the one a local edit says (its `base`), else the one the result followed (`shape_from`), else the first that is not a mask. */
export function beforeAfter(run: ImageRun): { before: BasketItem; after: BasketItem } | null {
  if (run.mode !== "edit" || run.status !== "done" || run.images.length === 0) return null;
  const pictures = run.inputs.filter((input) => input.role !== "mask");
  if (pictures.length === 0) return null;
  const wanted = run.options.local_edit?.base ?? run.options.shape_from ?? null;
  const before = (wanted !== null ? pictures.find((input) => input.position === wanted) : undefined) ?? pictures[0];
  return { before: { runId: run.id, imageId: before.id }, after: { runId: run.id, imageId: run.images[0].id } };
}
