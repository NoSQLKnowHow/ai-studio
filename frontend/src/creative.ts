// The Creative director and Story to screen (DESIGN.md §54, §56): what the server says of each session, and the small rules the page keeps beside it.

import type { Range } from "./types";
import type { LookLimits } from "./looks";

export type Counted = Range & { default: number };

export interface DirectorCaps {
  available: boolean;
  reason: string | null;
  judges: boolean | null; // whether a vision model is known to be there: null until something has looked
  judge_note: string | null;
  directions: Counted;
  rounds: Counted;
  keep: Counted;
  goal_chars: number;
}

export interface StoryCaps {
  available: boolean;
  reason: string | null;
  scenes: Counted;
  seconds: Counted;
  fade: Counted;
  motions: string[];
  motion_default: string;
  idea_chars: number;
}

/** `capabilities.creative`. Missing from a server of before 1.32. */
export interface CreativeCaps {
  looks: LookLimits;
  director: DirectorCaps;
  story: StoryCaps;
}

export type SessionStatus = "planning" | "making" | "judging" | "assembling" | "done" | "failed" | "canceled";
export const WORKING: readonly SessionStatus[] = ["planning", "making", "judging", "assembling"];
export const isWorking = (status: SessionStatus): boolean => WORKING.includes(status);

export interface SessionError {
  message: string;
  hint: string | null;
}

/** One picture of a director session: a direction in a round. */
export interface DirectorEntry {
  id: string; // r<round>d<n>
  round: number;
  order: number;
  title: string;
  prompt: string; // the direction's own words
  sent: string; // what the model was sent: the words and the look's
  negative: string;
  parent: string | null; // the entry this one refines
  state: "waiting" | "making" | "made" | "judged" | "failed";
  run_id: string | null;
  image_id: string | null;
  url?: string;
  thumb_url?: string;
  error: string | null;
  score: number | null; // the judge's opinion, 1 to 10, or null when it was not judged
  strengths: string;
  problems: string;
  next_prompt: string;
}

export interface DirectorOptions {
  directions: number;
  rounds: number;
  keep: number;
  image_model: string;
  aspect: string;
  look_id: string | null;
}

export interface DirectorSession {
  id: string;
  created_at: string;
  updated_at: string;
  goal: string;
  options: DirectorOptions;
  status: SessionStatus;
  message: string;
  error: SessionError | null;
  round: number;
  entries: DirectorEntry[];
  best: string[]; // entry ids, best first
  judges: boolean;
  look: { id: string; name: string } | null;
  active: boolean;
}

export interface StoryScene {
  n: number;
  title: string;
  caption: string;
  prompt: string;
  sent: string;
  state: "waiting" | "making" | "made" | "failed";
  run_id: string | null;
  image_id: string | null;
  url?: string;
  thumb_url?: string;
  error: string | null;
}

export interface StoryOptions {
  scenes: number;
  seconds: number;
  fade: number;
  motion: string;
  image_model: string;
  aspect: string;
  look_id: string | null;
  music_run_id: string | null;
}

export interface StorySession {
  id: string;
  created_at: string;
  updated_at: string;
  idea: string;
  title: string;
  options: StoryOptions;
  status: SessionStatus;
  message: string;
  error: SessionError | null;
  scenes: StoryScene[];
  film: { seconds: number; width: number; height: number; bytes: number; music: boolean; url: string } | null;
  look: { id: string; name: string } | null;
  active: boolean;
}

export interface DirectorForm {
  goal: string;
  directions: number;
  rounds: number;
  keep: number;
  lookId: string;
}

export interface StoryForm {
  idea: string;
  scenes: number;
  seconds: number;
  fade: number;
  motion: string;
  lookId: string;
  musicRunId: string;
}

export const directorDefaults = (caps: DirectorCaps): DirectorForm => ({ goal: "", directions: caps.directions.default, rounds: caps.rounds.default, keep: caps.keep.default, lookId: "" });
export const storyDefaults = (caps: StoryCaps): StoryForm => ({ idea: "", scenes: caps.scenes.default, seconds: caps.seconds.default, fade: caps.fade.default, motion: caps.motion_default, lookId: "", musicRunId: "" });

/** The body of a new director session: only what the form says, the look only when one is chosen. */
export function directorBody(form: DirectorForm, imageModel: string, aspect: string): Record<string, unknown> {
  return { goal: form.goal.trim(), directions: form.directions, rounds: form.rounds, keep: form.keep, aspect, ...(imageModel ? { image_model: imageModel } : {}), ...(form.lookId ? { look_id: form.lookId } : {}) };
}

export function storyBody(form: StoryForm, imageModel: string, aspect: string): Record<string, unknown> {
  return { idea: form.idea.trim(), scenes: form.scenes, seconds: form.seconds, fade: form.fade, motion: form.motion, aspect, ...(imageModel ? { image_model: imageModel } : {}),
    ...(form.lookId ? { look_id: form.lookId } : {}), ...(form.musicRunId ? { music_run_id: form.musicRunId } : {}) };
}

/** Why a form cannot be sent yet, in words, or null. The server checks the same and says the same. */
export function goalProblem(goal: string, max: number): string | null {
  const length = goal.trim().length;
  if (!length) return "Say what you want a picture of.";
  return length > max ? `The goal is ${length} characters; the limit is ${max}.` : null;
}

export function ideaProblem(idea: string, max: number): string | null {
  const length = idea.trim().length;
  if (!length) return "Say what the story is about.";
  return length > max ? `The idea is ${length} characters; the limit is ${max}.` : null;
}

/** How the film's length comes out: every picture for `seconds`, less the overlap of each cross-fade (the server's arithmetic, so that the form can say it before it is sent). */
export const filmSeconds = (scenes: number, seconds: number, fade: number): number => scenes * seconds - (scenes - 1) * fade;

/** The cross-fade must be less than half the time a picture is shown. */
export const fadeProblem = (seconds: number, fade: number): string | null =>
  fade * 2 >= seconds ? `The cross-fade (${fade} s) must be less than half the time a picture is shown (${seconds} s).` : null;

/** The best pictures of a session, best first, as entries (the ids in `best` that are there). */
export function bestOf(session: DirectorSession): DirectorEntry[] {
  const byId = new Map(session.entries.map((entry) => [entry.id, entry]));
  return session.best.map((id) => byId.get(id)).filter((entry): entry is DirectorEntry => entry !== undefined);
}

/** The entries of one round, in the order they were made. */
export const roundEntries = (session: DirectorSession, round: number): DirectorEntry[] => session.entries.filter((entry) => entry.round === round);

/** How many rounds the session has started. */
export const roundsOf = (session: DirectorSession): number => session.entries.reduce((most, entry) => Math.max(most, entry.round), 0);

/** The scores as the page words them: "7 of 10", or why there is none. */
export function scoreText(entry: DirectorEntry): string {
  if (entry.state === "failed") return "Not made";
  return entry.score === null ? "Not judged" : `${entry.score} of 10`;
}
