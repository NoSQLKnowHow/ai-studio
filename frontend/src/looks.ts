// Looks (DESIGN.md §53, the Consistency studio): a saved way for pictures to look, whose words are added to a prompt.
//
// The rule that adds them (`compose`) is written twice, here and in backend/studio/looks.py, and both are tested on the same cases (backend/tests/looks_contract.json): the page shows
// "what will be sent" and the server sends it, so the two must write the same text.

import type { Range } from "./types";

/** A look as the server keeps it. */
export interface Look {
  id: string;
  name: string;
  style: string; // how the pictures are made: the light, the colour, the material, the mood
  character: string; // who or what comes back in them
  pictures: string[]; // ids of up to four pictures that show the look
  created_at: string;
  updated_at: string;
}

/** What a person edits: a look without its id and dates. */
export interface LookForm {
  name: string;
  style: string;
  character: string;
  pictures: string[];
}

/** `capabilities.creative.looks`: the server's own limits. */
export interface LookLimits {
  max: number;
  name_chars: number;
  text_chars: number;
  pictures: number;
}

export const EMPTY_LOOK: LookForm = { name: "", style: "", character: "", pictures: [] };

const ENDERS = ".!?…";

/** One piece of a look as a sentence: white space made single, the first letter a capital, a full stop added when it does not end in one. Empty stays empty. */
export function sentence(text: string): string {
  const one = text.split(/\s+/).filter(Boolean).join(" ");
  if (!one) return "";
  const capital = one[0].toUpperCase() + one.slice(1);
  return ENDERS.includes(capital[capital.length - 1]) ? capital : `${capital}.`;
}

/** The prompt with a look's words after it: the prompt as it was written, then the character, then the style, each a sentence, one space between. No look, or a look with neither, is the prompt
 *  unchanged (and the prompt itself is never touched, so a person who reads what was sent recognises their words). */
export function compose(prompt: string, look: Pick<LookForm, "style" | "character"> | null): string {
  if (look === null) return prompt;
  const added = [sentence(look.character), sentence(look.style)].filter(Boolean);
  if (added.length === 0) return prompt;
  const base = prompt.trim();
  if (!base) return added.join(" ");
  return [base + (ENDERS.includes(base[base.length - 1]) ? "" : "."), ...added].join(" ");
}

/** What is wrong with a look being written, at its fields, or null: the same rules the server keeps. */
export function lookProblems(form: LookForm, limits: LookLimits): Partial<Record<"name" | "style" | "character", string>> {
  const out: Partial<Record<"name" | "style" | "character", string>> = {};
  const name = form.name.split(/\s+/).filter(Boolean).join(" ");
  if (!name) out.name = "Give the look a name.";
  else if (name.length > limits.name_chars) out.name = `The name is ${name.length} characters; the limit is ${limits.name_chars}.`;
  for (const key of ["style", "character"] as const) {
    const length = form[key].trim().length;
    if (length > limits.text_chars) out[key] = `The ${key} is ${length} characters; the limit is ${limits.text_chars}.`;
  }
  if (!form.style.trim() && !form.character.trim() && !out.name && !out.style && !out.character) out.style = "A look needs a style or a character (or both): nothing would be added to a prompt.";
  return out;
}

export const formOf = (look: Look): LookForm => ({ name: look.name, style: look.style, character: look.character, pictures: [...look.pictures] });

/** The look with this id among `looks`, or null (no id, or a look that has gone). */
export function lookById(looks: readonly Look[], id: string | null | undefined): Look | null {
  return id ? looks.find((look) => look.id === id) ?? null : null;
}

/** How many more pictures a look may take. */
export const roomFor = (form: LookForm, limits: Pick<LookLimits, "pictures">): number => Math.max(0, limits.pictures - form.pictures.length);

/** Toggle a picture in a look's list: added if there is room, removed if it is there. */
export function togglePicture(form: LookForm, imageId: string, limits: Pick<LookLimits, "pictures">): LookForm {
  if (form.pictures.includes(imageId)) return { ...form, pictures: form.pictures.filter((id) => id !== imageId) };
  return roomFor(form, limits) > 0 ? { ...form, pictures: [...form.pictures, imageId] } : form;
}

export type { Range };
