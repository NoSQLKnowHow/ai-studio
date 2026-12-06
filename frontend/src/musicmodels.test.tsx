import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "./api";
import { Header } from "./components/Header";
import { MusicPanel } from "./components/MusicPanel";
import { TrackCard } from "./components/TrackCard";
import { fillMusic } from "./promptUse";
import {
  COMPOSING_MODELS, buildMusicRequest, buildPlainDescription, compareRequests, defaultMusicForm, descriptionOf, effectiveForm, emptyFields, limitsOf, modelFacts, modelName, modelOf,
  musicFormFromRun, musicMeta, musicModelNote, musicModels, musicPhases, musicProblem, randomSeed, sanitizeMusicForm, usableModels, withModel, writeDescription, type MusicForm,
} from "./music";
import type { KeyValueStore } from "./options";
import { CAPS, STATUS, makeMusicRun, musicModels as fakeModels } from "./testdata";
import type { Capabilities, MusicModelInfo, WorkerStatus } from "./types";

// Three music models on one tab (DESIGN.md §51, criteria 576 to 592). What these protect, in a person's terms:
//   - **each model's own rules are the form's**: the lyrics box is not there for a model that cannot sing, the length and the steps are inside that model's limits, and its description is in the
//     style its card writes (the same cases the server's builder is tested with);
//   - **Try on every model sends the same words, length and seed to each model that can run**, each with its own steps, and says which it left out and why;
//   - **a run says which model made it** on its card, Reuse and Retry go back to that model, and an old run is MiniMax-Music3's;
//   - **a model that cannot run here is shown with its reason and cannot be chosen to send**, while the others work.

afterEach(cleanup);

const [MINIMAX, STABLE, ACE] = ["minimax-music3", "stable-audio-3", "ace-step"];
const form = (over: Partial<MusicForm> = {}): MusicForm => ({ ...defaultMusicForm(CAPS), ...over });
const withFields = (fields: Partial<Record<string, string>>, over: Partial<MusicForm> = {}): MusicForm => form({ fields: { ...emptyFields(), ...fields }, ...over });
const without = (id: string, why = "The Stable Audio 3.0 pipeline is not installed here."): Capabilities => ({
  ...CAPS, music: { ...CAPS.music, models: CAPS.music.models.map((m) => (m.id === id ? { ...m, available: false, state: "failed", reason: why, hint: "Rebuild the image." } : m)) },
});
const named = (id: string): MusicModelInfo => CAPS.music.models.find((m) => m.id === id)!;

// ---------------------------------------------------------------- the plain description
// The same cases as backend/studio/musicprompt.py GOLDEN_PLAIN: both sides must write the same text for the same fields.
const GOLDEN_PLAIN: [Record<string, string>, boolean, string][] = [
  [{ genre: "acoustic pop", mood: "warm and intimate, building gently", bpm: "96", key: "C major",
    instruments: "fingerpicked guitar and soft piano; brushed drums enter in the second half" }, true,
   "acoustic pop, warm and intimate, building gently, fingerpicked guitar and soft piano; brushed drums enter in the second half, instrumental, 96 BPM, in C major"],
  [{ genre: "indie folk", mood: "Hopeful.", bpm: "88", key: "F# minor", voice: "soft female lead, breathy", instruments: "acoustic guitar" }, false,
   "indie folk, Hopeful, acoustic guitar, vocals: soft female lead, breathy, 88 BPM, in F# minor"],
  [{ genre: "  lo-fi \n hip hop  ", key: "Bb" }, true, "lo-fi hip hop, instrumental, in Bb"],
  [{ genre: "Synthpop instrumental", bpm: "120" }, true, "Synthpop instrumental, 120 BPM"],
  [{}, true, "instrumental"],
  [{ voice: "ignored when instrumental", mood: "calm" }, true, "calm, instrumental"],
  [{}, false, ""],
];

describe("the plain description", () => {
  it.each(GOLDEN_PLAIN)("is written the same way on both sides: %j (instrumental %s)", (fields, instrumental, expected) => {
    expect(buildPlainDescription(fields, instrumental)).toBe(expected);
  });

  it("never names what must not be there: an instrumental says instrumental, not 'no vocals'", () => {
    for (const [fields, instrumental] of GOLDEN_PLAIN) {
      if (instrumental) expect(buildPlainDescription(fields, true).toLowerCase()).not.toMatch(/vocal|singing|without/);
    }
  });

  it("is chosen by the model's style, and the structured one is still MiniMax's", () => {
    const fields = { genre: "jazz", bpm: "100" };
    expect(writeDescription(fields, true, "plain")).toBe("jazz, instrumental, 100 BPM");
    expect(writeDescription(fields, true, "structured")).toContain("Global Metadata");
    expect(writeDescription(fields, true)).toContain("Instrumental, no vocals.");
  });
});

// ---------------------------------------------------------------- the models
describe("the models", () => {
  it("are what the server lists, the default one first when nothing is named, and a name the server does not have falls back", () => {
    expect(musicModels(CAPS).map((m) => m.id)).toEqual([MINIMAX, STABLE, ACE]);
    expect(modelOf(CAPS, ACE)?.name).toBe("ACE-Step 1.5");
    expect(modelOf(CAPS, "suno")?.id).toBe(MINIMAX);
    expect(modelOf(CAPS, undefined)?.id).toBe(MINIMAX);
    expect(modelOf({ ...CAPS, music: { ...CAPS.music, models: [] } }, ACE)).toBeNull();
    const none = { ...CAPS, music: { ...CAPS.music, models: undefined } } as unknown as Capabilities; // a server from before 1.31
    expect(musicModels(none)).toEqual([]);
    expect(limitsOf(none, ACE)).toEqual({ duration: CAPS.limits.music.duration, steps: CAPS.limits.music.steps });
  });

  it("say which can run here, and the limits are each model's own", () => {
    expect(usableModels(without(STABLE)).map((m) => m.id)).toEqual([MINIMAX, ACE]);
    expect(limitsOf(CAPS, STABLE).steps).toEqual({ min: 4, max: 32, default: 8 });
    expect(limitsOf(CAPS, MINIMAX).steps).toEqual({ min: 10, max: 60, default: 30 });
  });

  it("are named from the capabilities, else by the three names the page knows, else by their id", () => {
    expect(modelName(CAPS, STABLE)).toBe("Stable Audio 3.0");
    expect(modelName(null, ACE)).toBe("ACE-Step 1.5");
    expect(modelName(null, undefined)).toBe("MiniMax-Music3");
    expect(modelName(null, "suno")).toBe("suno");
  });

  it("have a sentence each that says what they are", () => {
    expect(modelFacts(named(MINIMAX))).toBe("Makes instrumental music, or songs with the lyrics you write. The length is only an upper bound: it may end a piece sooner, up to 5 min.");
    expect(modelFacts(named(STABLE))).toBe("Makes instrumental music only: there are no lyrics to write. Makes exactly the length you ask for, up to 5 min. Its files are gated: it needs your Hugging Face login.");
    expect(modelFacts(named(ACE))).toContain("Makes exactly the length you ask for");
    expect(modelFacts(without(STABLE).music.models[1])).toContain("It can't run on this server: The Stable Audio 3.0 pipeline is not installed here. Rebuild the image.");
  });

  it("agree with the page's list of the models that compose before they render", () => {
    expect(new Set(CAPS.music.models.filter((m) => m.compose).map((m) => m.id))).toEqual(new Set(COMPOSING_MODELS));
    expect(fakeModels().map((m) => m.id)).toEqual(CAPS.music.models.map((m) => m.id));
  });
});

// ---------------------------------------------------------------- the form
describe("the form for a model", () => {
  it("starts on the server's default model, with that model's own length and steps", () => {
    expect(defaultMusicForm(CAPS)).toMatchObject({ model: MINIMAX, duration: 60, steps: 30 });
    const aceDefault = { ...CAPS, music: { ...CAPS.music, default: ACE } };
    expect(defaultMusicForm(aceDefault)).toMatchObject({ model: ACE, duration: 60, steps: 8 });
  });

  it("changing the model puts the length inside its limits and the steps at its usual number, and keeps the words", () => {
    const short = { ...CAPS, music: { ...CAPS.music, models: CAPS.music.models.map((m) => (m.id === STABLE ? { ...m, duration: { min: 10, max: 120, default: 60 } } : m)) } };
    const start = withFields({ genre: "jazz" }, { duration: 250, steps: 45, lyricsOn: true, lyrics: "[Verse]\nla" });
    const moved = withModel(start, short, STABLE);
    expect(moved).toMatchObject({ model: STABLE, duration: 120, steps: 8, lyricsOn: true, lyrics: "[Verse]\nla" });
    expect(moved.fields.genre).toBe("jazz");
    expect(withModel(moved, short, MINIMAX)).toMatchObject({ model: MINIMAX, duration: 120, steps: 30 });
    expect(withModel(form({ duration: 5 }), CAPS, ACE).duration).toBe(10);
  });

  it("a model that cannot sing sends no lyrics, whatever the switch says, and the words are kept for a model that can", () => {
    const start = withFields({ genre: "folk", voice: "warm" }, { model: STABLE, lyricsOn: true, lyrics: "[Verse]\nla la" });
    expect(effectiveForm(start, CAPS).lyricsOn).toBe(false);
    const body = buildMusicRequest(start, CAPS);
    expect("lyrics" in body).toBe(false);
    expect(body.options.fields).toEqual({ genre: "folk" });
    expect(start.lyricsOn).toBe(true);
    expect(buildMusicRequest({ ...start, model: ACE }, CAPS).lyrics).toBe("[Verse]\nla la");
  });

  it("is written in the style of the model it is for, unless it was written by hand", () => {
    const fields = { genre: "ambient", mood: "calm" };
    expect(buildMusicRequest(withFields(fields, { model: MINIMAX }), CAPS).prompt).toContain("Global Metadata");
    expect(buildMusicRequest(withFields(fields, { model: STABLE }), CAPS).prompt).toBe("ambient, calm, instrumental");
    expect(buildMusicRequest(withFields(fields, { model: ACE, edited: true, text: "my words" }), CAPS).prompt).toBe("my words");
    expect(descriptionOf(withFields(fields), "plain")).toBe("ambient, calm, instrumental");
  });

  it("sends the model it is for, always", () => {
    for (const id of [MINIMAX, STABLE, ACE]) expect(buildMusicRequest(withFields({ genre: "x" }, { model: id }), CAPS).options.music_model).toBe(id);
  });

  it("is refused in words that name the model: a length or steps the model does not take, or a model that cannot run here", () => {
    expect(musicProblem(withFields({ genre: "x" }, { model: STABLE, steps: 33 }), CAPS)).toBe("Rendering steps must be from 4 to 32 for Stable Audio 3.0.");
    expect(musicProblem(withFields({ genre: "x" }, { model: ACE, duration: 301 }), CAPS)).toBe("Length must be a whole number of seconds from 10 to 300 for ACE-Step 1.5.");
    expect(musicProblem(withFields({ genre: "x" }, { model: STABLE, steps: 8 }), without(STABLE))).toBe("Stable Audio 3.0 can't run on this server: The Stable Audio 3.0 pipeline is not installed here. Choose another model.");
    expect(musicProblem(withFields({ genre: "x" }, { model: STABLE, lyricsOn: true, lyrics: "" , steps: 8 }), CAPS)).toBeNull(); // (the lyrics are not sent, so empty ones are no problem)
    expect(musicProblem(withFields({ genre: "x" }, { model: MINIMAX, lyricsOn: true, lyrics: "" }), CAPS)).toBe("Write the lyrics, or turn Add lyrics off for an instrumental track.");
  });

  it("a saved form from before 1.31 is the default model's, and one for a model that is gone is put right", () => {
    const old = sanitizeMusicForm({ fields: { genre: "jazz" }, duration: 45, steps: 30 }, CAPS);
    expect(old.repaired).toBe(false);
    expect(old.form).toMatchObject({ model: MINIMAX, duration: 45, steps: 30 });
    const gone = sanitizeMusicForm({ model: "suno", duration: 45 }, CAPS);
    expect(gone.repaired).toBe(true);
    expect(gone.form.model).toBe(MINIMAX);
    const saved = sanitizeMusicForm({ model: STABLE, duration: 200, steps: 8 }, CAPS);
    expect(saved.form).toMatchObject({ model: STABLE, duration: 200, steps: 8 });
    expect(sanitizeMusicForm({ model: STABLE, steps: 40 }, CAPS)).toMatchObject({ repaired: true, form: { model: STABLE, steps: 8 } }); // 40 is a MiniMax number, not Stable Audio's
  });
});

// ---------------------------------------------------------------- Try on every model
describe("Try on every model", () => {
  it("is one request per model that can run, the same words, length, versions and seed, and each model's own steps and style", () => {
    const { requests, left_out } = compareRequests(withFields({ genre: "ambient", bpm: "90" }, { duration: 120, tracks: 2, steps: 45 }), CAPS, 777);
    expect(left_out).toEqual([]);
    expect(requests.map((r) => r.model.id)).toEqual([MINIMAX, STABLE, ACE]);
    expect(requests.map((r) => r.body.options.music_model)).toEqual([MINIMAX, STABLE, ACE]);
    expect(requests.map((r) => r.body.options.steps)).toEqual([30, 8, 8]);
    expect(requests.every((r) => r.body.options.seed === 777 && r.body.options.duration === 120 && r.body.options.tracks === 2)).toBe(true);
    expect(requests[0].body.prompt).toContain("bpm is 90.");
    expect(requests[1].body.prompt).toBe("ambient, instrumental, 90 BPM");
    expect(requests.every((r) => !("lyrics" in r.body))).toBe(true);
    expect(requests.every((r) => r.body.options.fields.genre === "ambient")).toBe(true);
  });

  it("leaves out a model that cannot sing when there are lyrics, and one that cannot run, and says why", () => {
    const sung = compareRequests(withFields({ genre: "folk" }, { lyricsOn: true, lyrics: "[Verse]\nla la" }), without(ACE, "no."), 5);
    expect(sung.requests.map((r) => r.model.id)).toEqual([MINIMAX]);
    expect(sung.left_out.map((item) => item.why)).toEqual(["Stable Audio 3.0 makes instrumental music only.", "ACE-Step 1.5 can't run on this server."]);
    expect(sung.requests[0].body.lyrics).toBe("[Verse]\nla la");
  });

  it("holds a length to the longest each model goes", () => {
    const caps = { ...CAPS, music: { ...CAPS.music, models: CAPS.music.models.map((m) => (m.id === STABLE ? { ...m, duration: { min: 10, max: 120, default: 60 } } : m)) } };
    const { requests } = compareRequests(withFields({ genre: "x" }, { duration: 250 }), caps, 1);
    expect(requests.map((r) => r.body.options.duration)).toEqual([250, 120, 250]);
  });

  it("gives every model the form's own seed when it is locked, else the one it is handed", () => {
    expect(compareRequests(withFields({ genre: "x" }, { seedLocked: true, seed: 42 }), CAPS, 9).requests.every((r) => r.body.options.seed === 9)).toBe(true);
  });

  it("takes a random seed the server accepts, with room for the versions after it", () => {
    const { min, max } = CAPS.limits.seed;
    const versions = CAPS.limits.music.tracks.max; // the most versions one run makes; version n uses the seed n places after the first
    expect(versions).toBeGreaterThan(1); // with one version there is nothing to leave room for, and this test would prove nothing
    expect(randomSeed(CAPS, () => 0)).toBe(min);
    // The highest the draw can give is "just under 1" (Math.random never quite reaches it). The seed AND the last version's seed after it must still be ones the server takes: a draw
    // that could land on the very top would make the later versions' seeds fall outside the limit, and the server would refuse the whole run. (An earlier version of this test drew
    // 0.999999999, which is too far from 1 to reach the top of a range this wide, so it passed even with the room taken away.)
    const top = randomSeed(CAPS, () => 1 - Number.EPSILON);
    expect(top + (versions - 1)).toBeLessThanOrEqual(max);
    expect(top).toBeGreaterThan(max - 2 * versions); // and it does use nearly the whole range: not a cap far below what the server would take
  });
});

// ---------------------------------------------------------------- what a card says
describe("a track card", () => {
  const run = (model: string | undefined, over = {}) => {
    const base = makeMusicRun();
    return { ...base, options: { ...base.options, ...(model ? { music_model: model } : { music_model: undefined }), ...over } };
  };

  it("names the model first, and says the length is exact for a model that makes what it is asked", () => {
    expect(musicMeta(run(MINIMAX), null, CAPS)[0]).toBe("MiniMax-Music3");
    expect(musicMeta(run(MINIMAX), null, CAPS)[1]).toBe("up to 1 min");
    expect(musicMeta(run(ACE), null, CAPS).slice(0, 2)).toEqual(["ACE-Step 1.5", "1 min"]);
    expect(musicMeta(run(STABLE), null, CAPS)[1]).toBe("1 min");
  });

  it("an old run, which has no model in its options, is MiniMax-Music3's", () => {
    expect(musicMeta(run(undefined), null, CAPS).slice(0, 2)).toEqual(["MiniMax-Music3", "up to 1 min"]);
    expect(musicMeta(run(undefined), null)[0]).toBe("MiniMax-Music3");
  });

  it("shows two bars for a model that composes first and one for a diffusion model", () => {
    const progress = { run: "r", image: 1, of: 1, step: 3, steps: 8, stage: "render" } as never;
    expect(musicPhases(progress).map((p) => p.key)).toEqual(["compose", "render"]);
    expect(musicPhases(progress, false).map((p) => p.key)).toEqual(["render"]);
    expect(musicPhases(progress, false)[0].fraction).toBeCloseTo(3 / 8);
  });

  // The test above holds the RULE (musicPhases); this one holds that the CARD uses it with the run's own model. Without it a card could show a "Composing" bar that never moves for
  // Stable Audio and ACE-Step, which have no composing stage, and the person would think the run was stuck.
  describe("on screen, while it runs", () => {
    const running = (model: string | undefined) => {
      const base = makeMusicRun();
      return {
        ...base, status: "running" as const, tracks: [],
        options: { ...base.options, ...(model ? { music_model: model } : { music_model: undefined }) },
        progress: { run: base.id, image: 1, of: 1, step: 3, steps: 8, stage: "render" } as never,
      };
    };
    const card = (run: ReturnType<typeof running>) =>
      render(<TrackCard run={run} now={0} workerState="ready" transient={false} viewScope="kept" projects={controls} onReuse={nothing} onRetry={nothing} onCancel={nothing}
        onToggleKeep={nothing} onRestore={nothing} onDelete={nothing} onDeleteTrack={nothing} onCopy={nothing} />);
    const bars = () => [...document.querySelectorAll("[data-phase]")].map((el) => el.getAttribute("data-phase"));

    it("shows one bar, the rendering's, for Stable Audio 3.0 and for ACE-Step 1.5", () => {
      card(running(STABLE));
      expect(bars()).toEqual(["render"]);
      cleanup();
      card(running(ACE));
      expect(bars()).toEqual(["render"]);
    });

    it("shows the composing bar and then the rendering one for MiniMax-Music3, and for an old run that names no model", () => {
      card(running(MINIMAX));
      expect(bars()).toEqual(["compose", "render"]);
      cleanup();
      card(running(undefined));
      expect(bars()).toEqual(["compose", "render"]);
    });
  });

  it("Reuse and Retry go back to the model that made it", () => {
    const made = { ...run(ACE), prompt: buildPlainDescription({ genre: "jazz" }, true), options: { ...run(ACE).options, fields: { genre: "jazz" } }, lyrics: null };
    const reused = musicFormFromRun(made as never, CAPS, form());
    expect(reused.model).toBe(ACE);
    expect(reused.edited).toBe(false); // the words are what ACE-Step's own style builds from the boxes, so the boxes rebuild them
    const handWritten = musicFormFromRun({ ...made, prompt: "my own words" } as never, CAPS, form());
    expect(handWritten).toMatchObject({ model: ACE, edited: true, text: "my own words" });
    expect(musicFormFromRun(run(undefined) as never, CAPS, form({ model: STABLE })).model).toBe(MINIMAX);
  });
});

describe("the notes about the model that is loaded", () => {
  const worker = (over: Partial<WorkerStatus>): WorkerStatus => ({ ...STATUS.worker, ...over });
  it("name the model the form is for, and say another is loaded when it is", () => {
    const stable = named(STABLE);
    expect(musicModelNote(worker({ model: "music", engine: STABLE, state: "ready" }), stable)).toBeNull();
    expect(musicModelNote(worker({ model: "music", engine: MINIMAX, state: "ready" }), stable)).toContain("Another music model is loaded. Stable Audio 3.0 replaces it");
    expect(musicModelNote(worker({ model: "music", engine: STABLE, state: "loading" }), stable)).toBe("Stable Audio 3.0 is loading. A track you send now waits for it, then starts.");
    expect(musicModelNote(worker({ model: "image", engine: null, state: "ready" }), stable)).toContain("replaces it with Stable Audio 3.0");
    expect(musicModelNote(worker({ model: "image", engine: null, state: "unloaded" }), stable)).toContain("Stable Audio 3.0 isn't loaded");
  });
  it("without a chosen model say what they always said", () => {
    expect(musicModelNote(worker({ model: "music", engine: null, state: "ready" }))).toBeNull();
    expect(musicModelNote(worker({ model: "image", state: "ready" }))).toContain("replaces it with the music model");
  });
});

// ---------------------------------------------------------------- the header, and the Prompt builder's fill
describe("the header's model details", () => {
  // The pill's panel says which pipeline is loaded. With three music models "the music model" is no answer: it has to be the one the worker holds, or a person who loaded ACE-Step
  // would be told it was MiniMax and could not tell why a track sounds the way it does.
  const details = (engine: string | null, pipeline: string) => {
    const status = { ...STATUS, worker: { ...STATUS.worker, state: "ready" as const, model: "music" as const, engine, pipeline } } as never;
    render(<Header status={status} now={Date.now()} busy={false} tab="music" musicAvailable onModel={vi.fn(async () => true)} />);
    fireEvent.click(document.querySelector(".pill") as HTMLElement);
    return (screen.getByRole("region", { name: "Model details" }).querySelector("dd") as HTMLElement).textContent;
  };

  it("names the music model that is loaded", () => {
    expect(details(STABLE, "real")).toBe("Stable Audio 3.0");
    cleanup();
    expect(details(ACE, "real")).toBe("ACE-Step 1.5");
    cleanup();
    expect(details(MINIMAX, "real")).toBe("MiniMax-Music3");
  });

  it("says the music is made by the test pipeline when it is, whichever model is chosen", () => {
    expect(details(STABLE, "fake")).toBe("Test pipeline (fake music, no GPU)");
  });
});

describe("filling the Music form from the Prompt builder", () => {
  // The builder writes MiniMax's structured description. Whether the words are "what the boxes would build" (so the form keeps building them) or "written by hand" (so they are kept as
  // they are) is judged in the style of the model the form is FOR: Stable Audio's and ACE-Step's own style is the short plain one. Judged in the wrong style, the person would see the
  // description marked as hand-edited, and a later change in a box would no longer rewrite it.
  const fields = { genre: "jazz", bpm: "100" };
  const draft = (prompt: string) => ({ prompt, settings: { fields, instrumental: true } }) as never;
  const plain = writeDescription({ ...emptyFields(), ...fields }, true, "plain");
  const structured = writeDescription({ ...emptyFields(), ...fields }, true, "structured");

  it("takes the words as the boxes' own when they are the plain style, for a model whose style that is", () => {
    expect(plain).not.toBe(structured); // else this test proves nothing about which style was compared
    const filled = fillMusic(withModel(form(), CAPS, ACE), draft(plain), CAPS).form;
    expect(filled).toMatchObject({ model: ACE, edited: false, text: "" });
    expect(fillMusic(withModel(form(), CAPS, STABLE), draft(plain), CAPS).form.edited).toBe(false);
  });

  it("keeps the words as written when they are not that model's style: the plain words are not what MiniMax-Music3 would build", () => {
    expect(fillMusic(form(), draft(plain), CAPS).form).toMatchObject({ model: MINIMAX, edited: true, text: plain });
    expect(fillMusic(form(), draft(structured), CAPS).form.edited).toBe(false); // while the structured words are, for MiniMax
  });
});

// ---------------------------------------------------------------- the panel, as a person uses it
const memoryStore = (): KeyValueStore => {
  const data: Record<string, string> = {};
  return { available: true, get: (k) => data[k] ?? null, set: (k, v) => { data[k] = v; } };
};
const nothing = () => undefined;
const controls = { projects: [], nameMax: 60, onFile: nothing, onUnfile: nothing, onCreate: async () => null };

function panel(caps: Capabilities = CAPS, over: Record<string, unknown> = {}) {
  const onRun = vi.fn();
  const push = vi.fn();
  const view = render(
    <MusicPanel hidden={false} caps={caps} status={STATUS} store={memoryStore()} runs={[]} runsReady filterBar={null} loadProblem={null} empty={null} isTransient={() => false} viewScope="kept"
      projects={controls} deletedView={false} binned={{ onOpen: nothing, onRestore: nothing, onDeleteForever: nothing }} more={false} loadingOlder={false} now={0} push={push}
      onRun={onRun} onLoadOlder={nothing} onCancel={nothing} onToggleKeep={nothing} onRestore={nothing} onDelete={nothing} onDeleteTrack={nothing} onCopy={nothing} {...over} />,
  );
  return { onRun, push, view };
}
const choice = (id: string) => document.querySelector(`[data-model="${id}"]`) as HTMLButtonElement;
const type = (label: RegExp | string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });

describe("the Music panel with three models", () => {
  beforeEach(() => {
    vi.spyOn(api, "createMusicRun").mockImplementation(async (body) => makeMusicRun({ prompt: body.prompt, options: { ...makeMusicRun().options, music_model: body.options.music_model } }));
  });

  it("offers each model, starts on the default, and says what the chosen one is", () => {
    panel();
    expect(["minimax-music3", "stable-audio-3", "ace-step"].map((id) => choice(id).textContent)).toEqual(["MiniMax-Music3", "Stable Audio 3.0", "ACE-Step 1.5"]);
    expect(choice(MINIMAX).getAttribute("aria-checked")).toBe("true");
    expect(screen.getByTestId("music-model-about").textContent).toContain("it may end a piece sooner");
    expect(screen.getByRole("switch", { name: "Add lyrics" })).toBeTruthy();
    expect(screen.getByTestId("music-licence").textContent).toContain("MiniMax-Music3");
  });

  it("choosing a model that cannot sing takes the lyrics away and says why; choosing one that can brings them back as they were", () => {
    panel();
    fireEvent.click(screen.getByRole("switch", { name: "Add lyrics" }));
    fireEvent.change(screen.getByLabelText("Lyrics"), { target: { value: "[Verse]\nla la" } });
    fireEvent.click(choice(STABLE));
    expect(choice(STABLE).getAttribute("aria-checked")).toBe("true");
    expect(screen.queryByRole("switch", { name: "Add lyrics" })).toBeNull();
    expect(screen.queryByLabelText("Lyrics")).toBeNull();
    expect(document.querySelector('[data-note="instrumental-only"]')?.textContent).toContain("Stable Audio 3.0 makes instrumental music only");
    expect(screen.getByTestId("music-licence").textContent).toContain("HF_TOKEN");
    fireEvent.click(choice(ACE));
    expect((screen.getByLabelText("Lyrics") as HTMLTextAreaElement).value).toBe("[Verse]\nla la");
  });

  it("the boxes are the chosen model's: its steps, its usual number, and the length it makes exactly", () => {
    panel();
    fireEvent.click(screen.getByText("Advanced"));
    expect((screen.getByLabelText("Rendering steps") as HTMLInputElement).value).toBe("30");
    fireEvent.click(choice(STABLE));
    expect((screen.getByLabelText("Rendering steps") as HTMLInputElement).value).toBe("8");
    expect(screen.getByText(/Default 8 for Stable Audio 3.0/)).toBeTruthy();
    expect(screen.getByText(/This model makes exactly this length/)).toBeTruthy();
  });

  it("Make music sends the model it is on, in that model's style", async () => {
    const { onRun } = panel();
    fireEvent.click(choice(STABLE));
    type("Genre", "ambient");
    fireEvent.click(screen.getByRole("button", { name: "Make music" }));
    await waitFor(() => expect(onRun).toHaveBeenCalledTimes(1));
    const body = vi.mocked(api.createMusicRun).mock.calls[0][0];
    expect(body.options).toMatchObject({ music_model: STABLE, steps: 8, duration: 60 });
    expect(body.prompt).toBe("ambient, instrumental");
    expect("lyrics" in body).toBe(false);
  });

  it("Try on every model makes one run for each, with the same seed, and says so", async () => {
    const { onRun, push } = panel();
    type("Genre", "ambient");
    fireEvent.click(screen.getByRole("button", { name: "Try on every model" }));
    await waitFor(() => expect(onRun).toHaveBeenCalledTimes(3));
    const bodies = vi.mocked(api.createMusicRun).mock.calls.map((call) => call[0]);
    expect(bodies.map((b) => b.options.music_model)).toEqual([MINIMAX, STABLE, ACE]);
    expect(new Set(bodies.map((b) => b.options.seed)).size).toBe(1);
    expect(bodies[0].options.seed).not.toBeNull();
    expect(bodies.map((b) => b.options.steps)).toEqual([30, 8, 8]);
    expect(push).toHaveBeenCalledWith("info", expect.stringContaining("Started 3 tracks to compare: MiniMax-Music3, Stable Audio 3.0, ACE-Step 1.5."));
  });

  // The seed is the one thing that must be the SAME for every model, or the comparison is not fair (the models would be judged on different luck). The page decides which seed:
  // the form's own when the person locked it (to repeat a track), else one fresh random one for the whole set. `compareRequests` only passes along what it is handed, so these
  // two tests are what hold the page's choice.
  it("Try on every model gives every model the form's seed when it is locked", async () => {
    const { onRun } = panel();
    type("Genre", "ambient");
    fireEvent.click(screen.getByText("Advanced"));
    fireEvent.click(screen.getByLabelText("Lock seed"));
    type("Seed", "1234");
    fireEvent.click(screen.getByRole("button", { name: "Try on every model" }));
    await waitFor(() => expect(onRun).toHaveBeenCalledTimes(3));
    const seeds = vi.mocked(api.createMusicRun).mock.calls.map((call) => call[0].options.seed);
    expect(seeds).toEqual([1234, 1234, 1234]);
  });

  it("Try on every model gives every model one fresh random seed when the seed is not locked, whatever number the seed box still holds", async () => {
    const draw = vi.spyOn(Math, "random").mockReturnValue(0.5); // so the "random" seed is one the test can name
    try {
      const { onRun } = panel();
      type("Genre", "ambient");
      fireEvent.click(screen.getByText("Advanced"));
      fireEvent.click(screen.getByLabelText("Lock seed")); // lock it only to put a number in the box...
      type("Seed", "1234");
      fireEvent.click(screen.getByLabelText("Lock seed")); // ...then let it go: the box keeps 1234 but the seed is no longer the person's
      fireEvent.click(screen.getByRole("button", { name: "Try on every model" }));
      await waitFor(() => expect(onRun).toHaveBeenCalledTimes(3));
      const expected = randomSeed(CAPS, () => 0.5);
      expect(expected).not.toBe(1234);
      expect(vi.mocked(api.createMusicRun).mock.calls.map((call) => call[0].options.seed)).toEqual([expected, expected, expected]);
    } finally {
      draw.mockRestore();
    }
  });

  it("Try on every model needs something to describe, and is not offered when only one model can run", async () => {
    const { onRun } = panel();
    expect((screen.getByRole("button", { name: "Try on every model" }) as HTMLButtonElement).disabled).toBe(true);
    expect(onRun).not.toHaveBeenCalled();
    cleanup();
    const only = { ...CAPS, music: { ...CAPS.music, models: CAPS.music.models.map((m) => (m.id === MINIMAX ? m : { ...m, available: false, state: "failed", reason: "no" })) } };
    panel(only);
    expect(screen.queryByRole("button", { name: "Try on every model" })).toBeNull();
  });

  it("a model that cannot run is shown and cannot be chosen, with its reason, while the others work", () => {
    panel(without(STABLE));
    expect(choice(STABLE).disabled).toBe(true);
    expect(choice(STABLE).title).toContain("can't run on this server: The Stable Audio 3.0 pipeline is not installed here.");
    fireEvent.click(choice(STABLE));
    expect(choice(MINIMAX).getAttribute("aria-checked")).toBe("true");
    expect((screen.getByRole("button", { name: "Make music" }) as HTMLButtonElement).disabled).toBe(true); // nothing described yet
    type("Genre", "x");
    expect((screen.getByRole("button", { name: "Make music" }) as HTMLButtonElement).disabled).toBe(false);
  });

  it("a server that lists no models (from before 1.31) shows no model choice and works as it did", () => {
    const old = { ...CAPS, music: { ...CAPS.music, models: undefined } } as unknown as Capabilities;
    panel(old);
    expect(within(document.body).queryByTestId("music-models")).toBeNull();
    expect(screen.getByRole("switch", { name: "Add lyrics" })).toBeTruthy();
    expect(screen.getByTestId("music-licence").textContent).toContain("MiniMax-Music3");
  });
});
