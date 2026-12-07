// The Music tab's logic (DESIGN.md §26): the fields that build the description, the form and its saved copy, the request,
// and the words on a track card. Pure functions, so every rule is tested without a browser.

import type { KeyValueStore } from "./options";
import { olderSeedRule, seedsText } from "./seedrule";
import type { Capabilities, CreateMusicBody, MusicModelInfo, MusicRun, Progress, Range, WorkerStatus } from "./types";

export const MUSIC_FORM_KEY = "studio.music.v1";
export const TAB_KEY = "studio.tab.v1";
/** The first model's name, which its licence asks to be shown wherever it is used (DESIGN.md §26.8). Since 1.31 there are three (§51); each one's name, page and licence come from the server's
 *  capabilities, and this is what a run from before them is called, and the model the Music tab falls back on. */
export const MUSIC_MODEL_NAME = "MiniMax-Music3";
export const MUSIC_MODEL_URL = "https://huggingface.co/MiniMaxAI/MiniMax-Music3";
export const MINIMAX_ID = "minimax-music3";
/** The models that compose before they render (a language model writes the frames), by id: what a track card's two bars are for, without needing the capabilities. The test data's models say the same. */
export const COMPOSING_MODELS: ReadonlySet<string> = new Set([MINIMAX_ID]);

export const INSTRUMENTAL_PHRASE = "Instrumental, no vocals.";

/** The page's boxes, in the order it shows them. `voice` only exists with lyrics. */
export const FIELD_NAMES = ["genre", "mood", "bpm", "key", "instruments", "voice"] as const;
export type FieldName = (typeof FIELD_NAMES)[number];
export type Fields = Record<FieldName, string>;

/** The section tags the model's card lists. In the lyrics each goes on a line of its own (DESIGN.md §26.2). */
export const SECTION_TAGS = ["Intro", "Verse", "Pre-Chorus", "Chorus", "Post-Chorus", "Bridge", "Solo", "Instrumental", "Outro"] as const;

/** The length shortcuts (DESIGN.md §26.9): the real model is slow, so a short try is one click away. */
export const DURATION_CHIPS = [15, 30, 60, 120, 180, 300] as const;

// ------------------------------------------------------------------ the description (decision #42)
const clean = (text: unknown): string => String(text ?? "").split(/\s+/).filter(Boolean).join(" ");
const sentence = (text: string): string => {
  const t = clean(text);
  return !t || ".!?".includes(t[t.length - 1]) ? t : `${t}.`;
};

/** "C major" → "key is C, and scale is major."; a key with no scale → "key is C." */
export function keySentence(key: string): string {
  const t = clean(key);
  if (!t) return "";
  const space = t.indexOf(" ");
  return space < 0 ? `key is ${t}.` : `key is ${t.slice(0, space)}, and scale is ${t.slice(space + 1)}.`;
}

/** The description for these fields, in the layout the model's card recommends. Empty fields leave their line out; with
 *  lyrics (`instrumental` false) the Vocal Details section appears when there is a voice. This must give the same text
 *  as backend/studio/musicprompt.py (the same golden cases are tested on both sides). */
export function buildDescription(fields: Partial<Record<string, string>>, instrumental: boolean): string {
  const [genre, mood, bpm] = [clean(fields.genre), clean(fields.mood), clean(fields.bpm)];
  const [key, instruments, voice] = [clean(fields.key), clean(fields.instruments), clean(fields.voice)];
  const lines = ["Global Metadata"];
  const attributes = [bpm ? `bpm is ${bpm}.` : "", keySentence(key), sentence(genre)].filter(Boolean);
  if (attributes.length) lines.push(`Basic Attributes: ${attributes.join(" ")}`);
  if (mood) lines.push(`Global Emotional Progression: ${sentence(mood)}`);
  if (instrumental) lines.push(INSTRUMENTAL_PHRASE);
  else if (voice) lines.push("Vocal Details", `Vocal Gender & Timbre: ${sentence(voice)}`);
  if (instruments) lines.push("Arrangement", `Instrument Lifecycle Description: ${sentence(instruments)}`);
  return lines.join("\n");
}

/** The description in plain words, the style of Stable Audio 3.0's and ACE-Step 1.5's cards (DESIGN.md §51.2): the genre, the mood and the instruments, then `instrumental` (said as what it is,
 *  never as a lack: naming what must not be there can bring it) or the voice, then the tempo and the key. This must give the same text as `build_plain_description` in
 *  backend/studio/musicprompt.py (the same golden cases are tested on both sides). */
const bare = (text: string): string => { const t = clean(text); return t && ".!?".includes(t[t.length - 1]) ? t.slice(0, -1).trimEnd() : t; };
export function buildPlainDescription(fields: Partial<Record<string, string>>, instrumental: boolean): string {
  const [genre, mood, instruments, voice] = [bare(fields.genre ?? ""), bare(fields.mood ?? ""), bare(fields.instruments ?? ""), bare(fields.voice ?? "")];
  const [bpm, key] = [clean(fields.bpm), clean(fields.key)];
  const parts = [genre, mood, instruments];
  if (instrumental) {
    if (!parts.join(" ").toLowerCase().includes("instrumental")) parts.push("instrumental");
  } else if (voice) parts.push(`vocals: ${voice}`);
  if (bpm) parts.push(`${bpm} BPM`);
  if (key) parts.push(`in ${key}`);
  return parts.filter(Boolean).join(", ");
}

/** How a model's description is written (the server says which in its capabilities). */
export type DescriptionStyle = "structured" | "plain";
export const writeDescription = (fields: Partial<Record<string, string>>, instrumental: boolean, style: DescriptionStyle = "structured"): string =>
  style === "plain" ? buildPlainDescription(fields, instrumental) : buildDescription(fields, instrumental);

// ------------------------------------------------------------------ the models (DESIGN.md §51)
/** The server's music models, in the order it lists them (the first is MiniMax-Music3); empty from a server that does not list any. */
export const musicModels = (caps: Capabilities): MusicModelInfo[] => caps.music.models ?? [];

/** The model with this id: the one named, else the server's default, else the first listed; null only when the server lists none. */
export function modelOf(caps: Capabilities, id: string | undefined | null): MusicModelInfo | null {
  const all = musicModels(caps);
  return all.find((model) => model.id === id) ?? all.find((model) => model.id === caps.music.default) ?? all[0] ?? null;
}

/** The models that can run here now, in order. */
export const usableModels = (caps: Capabilities): MusicModelInfo[] => musicModels(caps).filter((model) => model.available);

/** A model's own limits for length and steps; the server's overall ones from a server that lists no models. */
export function limitsOf(caps: Capabilities, id: string | undefined | null): { duration: Range & { default: number }; steps: Range & { default: number } } {
  const model = modelOf(caps, id);
  return model ? { duration: model.duration, steps: model.steps } : { duration: caps.limits.music.duration, steps: caps.limits.music.steps };
}

/** What a run of this id is called on a card: the model's name from the capabilities, else the id (a model this server no longer lists). */
export function modelName(caps: Capabilities | null, id: string | undefined | null): string {
  const found = caps ? musicModels(caps).find((model) => model.id === (id ?? MINIMAX_ID)) : undefined;
  return found?.name ?? KNOWN_NAMES[id ?? MINIMAX_ID] ?? id ?? MUSIC_MODEL_NAME;
}
/** The names of the three models, for a place that has no capabilities in hand (the header's pill). */
const KNOWN_NAMES: Record<string, string> = { [MINIMAX_ID]: MUSIC_MODEL_NAME, "stable-audio-3": "Stable Audio 3.0", "ace-step": "ACE-Step 1.5" };

/** What a model is, in a sentence or two, for under the model choice: whether it sings, whether the length is exact, what it needs, and why it cannot run if it cannot. */
export function modelFacts(model: MusicModelInfo): string {
  const parts = [
    model.lyrics ? "Makes instrumental music, or songs with the lyrics you write." : "Makes instrumental music only: there are no lyrics to write.",
    model.exact_length ? `Makes exactly the length you ask for, up to ${durationText(model.duration.max)}.` : `The length is only an upper bound: it may end a piece sooner, up to ${durationText(model.duration.max)}.`,
  ];
  if (model.gated) parts.push("Its files are gated: it needs your Hugging Face login.");
  if (!model.available) parts.push(`It can't run on this server${model.reason ? `: ${model.reason}` : "."}${model.hint ? ` ${model.hint}` : ""}`);
  return parts.join(" ");
}

/** A seed to give every model of "Try on every model" when the form's is not locked: any whole number the server takes, leaving room for the versions after it. */
export function randomSeed(caps: Capabilities, random: () => number = Math.random): number {
  const { min, max } = caps.limits.seed;
  return min + Math.floor(random() * (max - min - caps.limits.music.tracks.max + 1));
}

// ------------------------------------------------------------------ the form
export interface MusicForm {
  model: string; // the id of the model it is for (DESIGN.md §51); the boxes and limits are that model's
  fields: Fields;
  lyricsOn: boolean; // false = instrumental
  lyrics: string;
  edited: boolean; // the description was changed by hand: the fields no longer rewrite it (until Rebuild)
  text: string; // that hand-written description; only used while `edited`
  duration: number; // seconds, an upper bound
  tracks: number; // versions of the same description
  steps: number; // rendering steps
  seedLocked: boolean; // false = a new random seed every run, as for pictures (decision #11)
  seed: number;
}

export const emptyFields = (): Fields => ({ genre: "", mood: "", bpm: "", key: "", instruments: "", voice: "" });

export function defaultMusicForm(caps: Capabilities): MusicForm {
  const model = modelOf(caps, caps.music.default);
  const limits = limitsOf(caps, model?.id);
  return {
    model: model?.id ?? MINIMAX_ID,
    fields: emptyFields(), lyricsOn: false, lyrics: "", edited: false, text: "",
    duration: limits.duration.default, tracks: caps.limits.music.tracks.min, steps: limits.steps.default, seedLocked: false, seed: 42,
  };
}

/** The form as it will be sent: a model that cannot sing sends no lyrics and no voice whatever the switch says (the switch is hidden for it, and the words it left behind are kept for
 *  when a model that sings is chosen again). Every function below that builds something to send takes this. */
export function effectiveForm(form: MusicForm, caps: Capabilities): MusicForm {
  const model = modelOf(caps, form.model);
  return model && !model.lyrics && form.lyricsOn ? { ...form, lyricsOn: false } : form;
}

/** Choose another model: the length and the steps are put inside that model's limits (the steps go to its usual number, since a number of steps means something different for each), and the
 *  description, the lyrics and the rest stay as they are. */
export function withModel(form: MusicForm, caps: Capabilities, id: string): MusicForm {
  const limits = limitsOf(caps, id);
  const model = modelOf(caps, id);
  return { ...form, model: model?.id ?? form.model, duration: Math.min(Math.max(form.duration, limits.duration.min), limits.duration.max), steps: limits.steps.default };
}

/** The description that will be sent: the hand-written one if there is one, else what the fields build, in the style of the model the form is for. */
export function descriptionOf(form: MusicForm, style: DescriptionStyle = "structured"): string {
  return form.edited ? form.text : writeDescription(form.fields, !form.lyricsOn, style);
}

/** Whether there is anything to describe: a hand-written description, or a field that says something. (The builder
 *  always writes a heading, so an empty form must not count as a description.) Voice only counts with lyrics. */
export function hasDescription(form: MusicForm): boolean {
  if (form.edited) return form.text.trim() !== "";
  return FIELD_NAMES.some((name) => (name !== "voice" || form.lyricsOn) && form.fields[name].trim() !== "");
}

const inRange = (value: unknown, range: Range): value is number => typeof value === "number" && Number.isInteger(value) && value >= range.min && value <= range.max;

/** The reason a form cannot be sent yet, in words, or null. */
export function musicProblem(given: MusicForm, caps: Capabilities): string | null {
  const m = caps.limits.music;
  const model = modelOf(caps, given.model);
  const form = effectiveForm(given, caps);
  const own = limitsOf(caps, form.model);
  if (model && !model.available) return `${model.name} can't run on this server${model.reason ? `: ${model.reason}` : "."} Choose another model.`;
  if (!hasDescription(form)) return "Describe the music: fill in at least one field, or write the description yourself.";
  const description = descriptionOf(form, model?.description).trim();
  if (description.length > m.description_chars) return `The description is ${description.length} characters; the limit is ${m.description_chars}.`;
  if (form.lyricsOn && !form.lyrics.trim()) return "Write the lyrics, or turn Add lyrics off for an instrumental track.";
  if (form.lyricsOn && form.lyrics.trim().length > m.lyrics_chars) return `The lyrics are ${form.lyrics.trim().length} characters; the limit is ${m.lyrics_chars}.`;
  if (!inRange(form.duration, own.duration)) return `Length must be a whole number of seconds from ${own.duration.min} to ${own.duration.max}${model ? ` for ${model.name}` : ""}.`;
  if (!inRange(form.tracks, m.tracks)) return `Versions must be from ${m.tracks.min} to ${m.tracks.max}.`;
  if (!inRange(form.steps, own.steps)) return `Rendering steps must be from ${own.steps.min} to ${own.steps.max}${model ? ` for ${model.name}` : ""}.`;
  if (form.seedLocked && !inRange(form.seed, caps.limits.seed)) return `The seed must be from ${caps.limits.seed.min} to ${caps.limits.seed.max}.`;
  return null;
}

/** Every saved value is checked on its own, so an old or damaged one resets only itself (as for the picture options). */
export function sanitizeMusicForm(raw: unknown, caps: Capabilities): { form: MusicForm; repaired: boolean } {
  const defaults = defaultMusicForm(caps);
  if (raw === null || typeof raw !== "object" || Array.isArray(raw)) return { form: defaults, repaired: raw !== null && raw !== undefined };
  const r = raw as Record<string, unknown>;
  const m = caps.limits.music;
  let repaired = false;
  // the model first, because the length and the steps that are allowed are the model's; a saved form from before 1.31 has none, and is the default model's
  const known = musicModels(caps).some((model) => model.id === r.model);
  if ("model" in r && !known && musicModels(caps).length > 0) repaired = true;
  const modelId = known ? (r.model as string) : defaults.model;
  const own = limitsOf(caps, modelId);
  const lengthAndSteps = modelId === defaults.model ? defaults : { ...defaults, duration: own.duration.default, steps: own.steps.default };
  function pick<K extends keyof MusicForm>(key: K, valid: (v: unknown) => boolean): MusicForm[K] {
    const fallback = key === "duration" || key === "steps" ? lengthAndSteps[key] : defaults[key];
    if (!(key in r)) return fallback;
    if (valid(r[key])) return r[key] as MusicForm[K];
    repaired = true;
    return fallback;
  }
  const fields = emptyFields();
  const savedFields = r.fields;
  if (savedFields !== undefined) {
    if (savedFields === null || typeof savedFields !== "object" || Array.isArray(savedFields)) repaired = true;
    else {
      for (const name of FIELD_NAMES) {
        const value = (savedFields as Record<string, unknown>)[name];
        if (value === undefined) continue;
        if (typeof value === "string" && value.length <= m.field_chars) fields[name] = value;
        else repaired = true;
      }
    }
  }
  const lyricsOn = pick("lyricsOn", (v) => typeof v === "boolean");
  const form: MusicForm = {
    model: modelId,
    fields,
    lyricsOn,
    lyrics: pick("lyrics", (v) => typeof v === "string" && v.length <= m.lyrics_chars),
    edited: pick("edited", (v) => typeof v === "boolean"),
    text: pick("text", (v) => typeof v === "string" && v.length <= m.description_chars),
    duration: pick("duration", (v) => inRange(v, own.duration)),
    tracks: pick("tracks", (v) => inRange(v, m.tracks)),
    steps: pick("steps", (v) => inRange(v, own.steps)),
    seedLocked: pick("seedLocked", (v) => typeof v === "boolean"),
    seed: pick("seed", (v) => inRange(v, caps.limits.seed)),
  };
  if (form.edited && !form.text.trim()) form.edited = false; // an empty hand-written description is no description
  return { form, repaired };
}

export function loadMusicForm(caps: Capabilities, store: KeyValueStore): { form: MusicForm; repaired: boolean } {
  const text = store.get(MUSIC_FORM_KEY);
  if (text === null) return { form: defaultMusicForm(caps), repaired: false };
  try {
    return sanitizeMusicForm(JSON.parse(text), caps);
  } catch {
    return { form: defaultMusicForm(caps), repaired: true };
  }
}

export function saveMusicForm(form: MusicForm, store: KeyValueStore): void {
  store.set(MUSIC_FORM_KEY, JSON.stringify(form));
}

// ------------------------------------------------------------------ requests
/** What the fields said, for the server to keep for Reuse. Empty ones are left out, and so is Voice without lyrics. */
function fieldsToSend(form: MusicForm): Record<string, string> {
  const out: Record<string, string> = {};
  for (const name of FIELD_NAMES) {
    if (name === "voice" && !form.lyricsOn) continue;
    const value = form.fields[name].trim();
    if (value) out[name] = value;
  }
  return out;
}

/** The request for this form, for the model it is for (DESIGN.md §51). No lyrics means an instrumental track (the server sends the [Instrumental] tag); a model that cannot sing sends none whatever
 *  the switch says. The description is in that model's style unless it was written by hand. */
export function buildMusicRequest(given: MusicForm, caps: Capabilities): CreateMusicBody {
  const form = effectiveForm(given, caps);
  const model = modelOf(caps, form.model);
  return {
    mode: "music",
    prompt: descriptionOf(form, model?.description).trim(),
    ...(form.lyricsOn ? { lyrics: form.lyrics.trim() } : {}),
    options: {
      ...(model ? { music_model: model.id } : {}),
      duration: form.duration,
      tracks: form.tracks,
      steps: form.steps,
      seed: form.seedLocked ? form.seed : null,
      fields: fieldsToSend(form),
    },
  };
}

/** What "Try on every model" would send: one request for each model that can run here, with the same fields, lyrics, length, versions and seed, each description written in that model's own style and each
 *  model's usual steps (a number of steps means something different for each). A model that cannot do what the form asks (lyrics, for one that cannot sing) is left out, with the reason; a
 *  length longer than a model goes is the longest it goes. `seed` is the one every model is given: the form's if it is locked, else one chosen by the caller, so that the runs can be compared. */
export function compareRequests(given: MusicForm, caps: Capabilities, seed: number): { requests: Array<{ model: MusicModelInfo; body: CreateMusicBody }>; left_out: Array<{ model: MusicModelInfo; why: string }> } {
  const requests: Array<{ model: MusicModelInfo; body: CreateMusicBody }> = [];
  const left_out: Array<{ model: MusicModelInfo; why: string }> = [];
  for (const model of musicModels(caps)) {
    if (!model.available) { left_out.push({ model, why: `${model.name} can't run on this server.` }); continue; }
    if (given.lyricsOn && !model.lyrics) { left_out.push({ model, why: `${model.name} makes instrumental music only.` }); continue; }
    const form: MusicForm = { ...given, model: model.id, steps: model.steps.default, duration: Math.min(Math.max(given.duration, model.duration.min), model.duration.max), seedLocked: true, seed };
    requests.push({ model, body: buildMusicRequest(form, caps) });
  }
  return { requests, left_out };
}

/** Retry: the same request again, the same seed and the same model included (a run from before 1.31 was MiniMax-Music3's). */
export function musicRetryRequest(run: MusicRun): CreateMusicBody {
  return {
    mode: "music",
    prompt: run.prompt,
    ...(run.lyrics ? { lyrics: run.lyrics } : {}),
    options: {
      music_model: run.options.music_model ?? MINIMAX_ID, duration: run.options.duration, tracks: run.options.tracks, steps: run.options.steps, seed: run.options.seed, fields: run.options.fields,
      ...(olderSeedRule(run.options.tracks, run.options.seed_spread) ? { seed_spread: false } : {}), // a run made before 1.32 with several versions gets its consecutive seeds again (DESIGN.md §57)
    },
  };
}

/** Reuse: the fields, the description (marked as hand-written if it is not what the fields build), the lyrics and the
 *  settings, with the seed locked, clamped to today's limits. */
export function musicFormFromRun(run: MusicRun, caps: Capabilities, current: MusicForm): MusicForm {
  const fields = emptyFields();
  for (const name of FIELD_NAMES) {
    const value = run.options.fields[name];
    if (typeof value === "string") fields[name] = value;
  }
  const lyricsOn = run.lyrics !== null;
  const model = modelOf(caps, run.options.music_model ?? MINIMAX_ID);
  const edited = run.prompt !== writeDescription(fields, !lyricsOn, model?.description);
  const merged: MusicForm = {
    ...current,
    model: model?.id ?? current.model,
    fields, lyricsOn, lyrics: run.lyrics ?? current.lyrics, edited, text: run.prompt,
    duration: run.options.duration, tracks: run.options.tracks, steps: run.options.steps, seedLocked: true, seed: run.options.seed,
  };
  return sanitizeMusicForm(merged, caps).form;
}

/** Put `[Tag]` on a line of its own at the caret (or over the selection): text on the same line as a tag is dropped
 *  by the model (DESIGN.md §26.2), so the tag gets a line break before it if it is not at a line start, and one after,
 *  where the caret lands. Null if the result would be longer than `limit`. */
export function insertTag(text: string, from: number, to: number, tag: string, limit: number): { text: string; caret: number } | null {
  const before = text.slice(0, from);
  let after = text.slice(to);
  const lead = before === "" || before.endsWith("\n") ? "" : "\n";
  if (after.startsWith("\n")) after = after.slice(1); // the line break after the tag is the one that was there
  const inserted = `${lead}[${tag}]\n`;
  const next = before + inserted + after;
  if (next.length > limit) return null;
  return { text: next, caret: before.length + inserted.length };
}

// ------------------------------------------------------------------ words
/** "45 s", "1 min", "1 min 30 s". */
export function durationText(seconds: number): string {
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return `${s} s`;
  const m = Math.floor(s / 60);
  const rest = s % 60;
  return rest ? `${m} min ${rest} s` : `${m} min`;
}

/** A track's length as a player shows it: "0:47", "1:00", "10:05". */
export function clock(seconds: number): string {
  const s = Math.max(0, Math.round(seconds));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

export function chipsFor(range: Range): number[] {
  return DURATION_CHIPS.filter((seconds) => seconds >= range.min && seconds <= range.max);
}

/** A short name for a track card (its accessible name, the viewer of a screen reader): the genre if there is one, else
 *  the mood or the instruments, else the start of the description. */
export function musicTitle(run: MusicRun): string {
  const f = run.options.fields;
  const pick = f.genre || f.mood || f.instruments;
  return clean(pick || run.prompt.replace(/^Global Metadata\s*/, "")).slice(0, 80);
}

/** The seeds of a run's versions as the card says them (DESIGN.md §57): "seed 10 and 2 others" since 1.32, "seeds 10–12" for a run made before. */
export function musicSeedText(run: MusicRun): string {
  const { seed, tracks, seed_spread } = run.options;
  return seedsText(seed, tracks, seed_spread);
}

/** The one line of settings under a track card's description: the model first (DESIGN.md §51), then the length (an upper bound for a model that may end sooner, the length itself for one that makes
 *  exactly what it is asked), the steps and the seed. */
export function musicMeta(run: MusicRun, took: string | null, caps: Capabilities | null = null): string[] {
  const o = run.options;
  const exact = caps ? modelOf(caps, o.music_model ?? MINIMAX_ID)?.exact_length === true : false;
  const meta = [modelName(caps, o.music_model), `${exact ? "" : "up to "}${durationText(o.duration)}`, `${o.steps} steps`, musicSeedText(run)];
  if (o.tracks > 1) meta.splice(2, 0, `${o.tracks} versions`);
  if (took) meta.push(took);
  return meta;
}

/** A track's own line: which version, and how long the model really made it (it can end a piece sooner than asked). */
export function trackLabel(index: number, total: number, seconds: number, asked: number): string {
  const which = total > 1 ? `Version ${index + 1} of ${total}` : "Track";
  const length = clock(seconds);
  return Math.round(seconds) < asked ? `${which} · ${length} (you allowed up to ${clock(asked)})` : `${which} · ${length}`;
}

export type PhaseKey = "compose" | "render";
export interface Phase {
  key: PhaseKey;
  label: string;
  fraction: number; // 0 to 1
}

const ORDER: Record<string, number> = { compose: 0, render: 1, finish: 2 };

/** The two phases of making a track, each with its own bar (DESIGN.md §26.1): composing, frame by frame, then
 *  rendering, step by step. A phase before the one in progress is full, one after it is empty. `finish` fills both. */
export function musicPhases(progress: Progress | null, composes = true): Phase[] {
  const at = progress?.stage ? ORDER[progress.stage] ?? 0 : -1;
  const own = progress ? Math.min(1, Math.max(0, progress.step / Math.max(1, progress.steps))) : 0;
  const fill = (index: number): number => (at > index ? 1 : at === index ? own : 0);
  const render: Phase = { key: "render", label: "Rendering", fraction: fill(1) };
  // a diffusion model (Stable Audio 3.0, ACE-Step 1.5) has no composing stage: one bar, the rendering's (DESIGN.md §51.5)
  return composes ? [{ key: "compose", label: "Composing", fraction: fill(0) }, render] : [render];
}

/** What a running card says under its bars. */
export function musicProgressText(progress: Progress | null, canceling: boolean): string {
  if (!progress) return canceling ? "Stopping…" : "Starting…";
  const version = progress.of > 1 ? `Version ${progress.image} of ${progress.of} · ` : "";
  const stage = progress.stage;
  const detail =
    stage === "finish" ? "finishing the sound…"
    : stage === "render" ? `rendering, step ${progress.step} of ${progress.steps}`
    : `composing, ${Math.round((progress.step / Math.max(1, progress.steps)) * 100)}%`;
  return `${version}${detail}${canceling ? " · stopping at the next step…" : ""}`;
}

/** What the Music tab says about the model, so a long first wait is no surprise (DESIGN.md §26.4, §51.5). Null when the music model chosen is loaded and nothing needs saying. `chosen` is the
 *  model the form is for, `engine` (the worker's) which music model is loaded. */
export function musicModelNote(worker: WorkerStatus, chosen: MusicModelInfo | null = null): string | null {
  const live = worker.state === "ready" || worker.state === "busy";
  const name = chosen?.name ?? "The music model";
  const loadedIsChosen = !chosen || !worker.engine || worker.engine === chosen.id;
  if (worker.model === "music" && loadedIsChosen && live) return null;
  if (worker.model === "music" && loadedIsChosen && worker.state === "loading") return `${name === "The music model" ? name : `${name}`} is loading. A track you send now waits for it, then starts.`;
  if (worker.model === "music" && live && !loadedIsChosen) {
    return `Another music model is loaded. ${name} replaces it, which takes a while the first time; only one model is in memory at a time.`;
  }
  if (worker.model === "image" && live) {
    return `The image model is loaded. A track replaces it with ${chosen ? name : "the music model"}, which takes a while the first time; your next picture loads the image model again.`;
  }
  return `${name === "The music model" ? "The music model isn't" : `${name} isn't`} loaded. It loads for your first track, which takes a while (Load music model does it now).`;
}

// ------------------------------------------------------------------ the tab
// Vector (DESIGN.md §31.7 answer 9, §31.12.8) is the third tab, after Images and Music, so the first two keep their places.
// The Prompt builder (DESIGN.md §37.2, criterion 221) is the fourth, after Vector, so the others keep their places.
export type TabId = "images" | "music" | "vector" | "builder" | "speech" | "video" | "director";
export const TABS: { id: TabId; label: string }[] = [
  { id: "images", label: "Images" },
  { id: "music", label: "Music" },
  { id: "vector", label: "Vector" },
  { id: "builder", label: "Prompt builder" },
  { id: "speech", label: "Speech" }, // the fifth tab, after the Prompt builder (DESIGN.md §38.2)
  { id: "video", label: "Video" }, // the sixth tab, after Speech (DESIGN.md §46.11)
  { id: "director", label: "Director" }, // the seventh, after Video: the Creative director and Story to screen (DESIGN.md §54, §56)
];

export function readTab(store: KeyValueStore): TabId {
  const saved = store.get(TAB_KEY);
  return saved === "music" || saved === "vector" || saved === "builder" || saved === "speech" || saved === "video" || saved === "director" ? saved : "images";
}

export function saveTab(tab: TabId, store: KeyValueStore): void {
  store.set(TAB_KEY, tab);
}

/** The tab one step from `current` for an arrow key (wrapping), or the first or last for Home and End. */
export function tabAfterKey(current: TabId, key: string): TabId | null {
  const at = TABS.findIndex((tab) => tab.id === current);
  switch (key) {
    case "ArrowRight":
      return TABS[(at + 1) % TABS.length].id;
    case "ArrowLeft":
      return TABS[(at - 1 + TABS.length) % TABS.length].id;
    case "Home":
      return TABS[0].id;
    case "End":
      return TABS[TABS.length - 1].id;
    default:
      return null;
  }
}
