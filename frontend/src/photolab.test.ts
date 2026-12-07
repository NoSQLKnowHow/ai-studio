import { describe, expect, it } from "vitest";
import { beforeAfter, LAB_GROUPS, LAB_RECIPES, recipeById, whereNote } from "./photolab";
import { makeRun } from "./testdata";
import type { ImageRun, RunInput } from "./types";

// The Photo lab (DESIGN.md §55, criteria 648 to 651). What these protect, in a person's terms: **a recipe says where it belongs and what must stay**, and **Before / after compares the picture
// that was edited with what came out**, not a mask, not the wrong picture of several, and not an edit that did not finish.

const input = (position: number, over: Partial<RunInput> = {}): RunInput => ({ position, role: "reference", id: `in${position}`, width: 100, height: 100, has_alpha: false, url: `/api/images/in${position}`, thumb_url: null, ...over } as RunInput);
const edit = (over: Partial<ImageRun> = {}, options: Partial<ImageRun["options"]> = {}): ImageRun =>
  makeRun({ mode: "edit", inputs: [input(1), input(2)], images: [{ id: "out1", idx: 0, seed: 1, width: 100, height: 100, has_alpha: false, url: "/api/images/out1", thumb_url: null, download_url: "" } as never], options: { ...makeRun().options, ...options }, ...over });

describe("the recipes", () => {
  it("are what a photographer asks for, each once, in groups the page lists", () => {
    expect(new Set(LAB_RECIPES.map((recipe) => recipe.id)).size).toBe(LAB_RECIPES.length);
    expect(new Set(LAB_RECIPES.map((recipe) => recipe.group))).toEqual(new Set(LAB_GROUPS));
    expect(LAB_RECIPES.length).toBeGreaterThanOrEqual(8);
  });

  it("are sentences for the model, each saying what to change and what must stay", () => {
    for (const recipe of LAB_RECIPES) {
      expect(recipe.prompt.length, recipe.id).toBeGreaterThan(60);
      expect(recipe.prompt.length, recipe.id).toBeLessThan(400);
      expect(recipe.prompt, recipe.id).toMatch(/\.$/);
      expect(recipe.prompt.toLowerCase(), recipe.id).toMatch(/keep|keeping|nothing else|stay|exactly|no smoothing|without/); // what must stay as it is
    }
  });

  it("belong to a marked part when they remove or retouch, and to the whole picture when they change the light or the look", () => {
    expect(LAB_RECIPES.filter((recipe) => recipe.where === "marked").map((recipe) => recipe.id)).toEqual(["dust", "distraction", "sky", "skin", "eyes"]);
    expect(LAB_RECIPES.filter((recipe) => recipe.where === "whole").map((recipe) => recipe.id)).toEqual(["warm", "cool", "shadows", "bw", "film"]);
  });

  it("tell the person where each belongs, and what is kept", () => {
    expect(whereNote(recipeById("dust")!)).toMatch(/Mark the part first.*byte for byte/);
    expect(whereNote(recipeById("warm")!)).toMatch(/whole picture.*Before \/ after/);
    expect(recipeById("nothing")).toBeUndefined();
  });
});

describe("Before / after", () => {
  it("compares the first picture with the result of a plain edit", () => {
    expect(beforeAfter(edit())).toEqual({ before: { runId: expect.any(String), imageId: "in1" }, after: { runId: expect.any(String), imageId: "out1" } });
  });

  it("compares the picture a local edit was made on, whichever place it has", () => {
    const run = edit({ inputs: [input(1), input(2), input(3, { role: "mask" })] }, { local_edit: { base: 2, grow: 8, feather: 6 } });
    expect(beforeAfter(run)?.before.imageId).toBe("in2");
  });

  it("never takes the mask for the picture", () => {
    const run = edit({ inputs: [input(1, { role: "mask" }), input(2)] });
    expect(beforeAfter(run)?.before.imageId).toBe("in2");
    expect(beforeAfter(edit({ inputs: [input(1, { role: "mask" })] }))).toBeNull();
  });

  it("follows the picture the result's shape followed, when that was chosen", () => {
    expect(beforeAfter(edit({}, { shape_from: 2 }))?.before.imageId).toBe("in2");
  });

  it("falls back to the first picture when the one named is not there", () => {
    expect(beforeAfter(edit({}, { shape_from: 9 }))?.before.imageId).toBe("in1");
  });

  it("is not offered for a Generate, an edit that is not done, or one with no result", () => {
    expect(beforeAfter(makeRun())).toBeNull();
    expect(beforeAfter(edit({ status: "running" }))).toBeNull();
    expect(beforeAfter(edit({ status: "failed" }))).toBeNull();
    expect(beforeAfter(edit({ images: [] }))).toBeNull();
    expect(beforeAfter(edit({ inputs: [] }))).toBeNull();
  });
});
