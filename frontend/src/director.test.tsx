import { act, cleanup, fireEvent, render, renderHook, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "./api";
import { DirectorPanel } from "./components/DirectorPanel";
import {
  bestOf, directorBody, directorDefaults, fadeProblem, filmSeconds, goalProblem, ideaProblem, isWorking, roundEntries, roundsOf, scoreText, storyBody, storyDefaults,
  type DirectorEntry, type DirectorSession, type StorySession,
} from "./creative";
import type { Look } from "./looks";
import { CAPS, makeMusicRun, makeTrack } from "./testdata";
import type { Capabilities } from "./types";
import { ACTIVE_MS, useCreativeSessions, type Sessions } from "./useCreativeSessions";

// The Director tab (DESIGN.md §54, §56, criteria 630 to 647). What these protect, in a person's terms:
//   - **the form says what will happen before it happens**: how many pictures, how long the film, and why it cannot start yet (no words, a cross-fade that is too long, no Prompt builder);
//   - **what is sent is what the form said**, and a look or a model only when one was chosen;
//   - **a session is shown as it is**: which round, which pictures, what the judge said of each in its own words, the best ranked first, and an honest line that the scores are a model's
//     opinion and that a picture that was not judged says so; a failure says why;
//   - **nothing is kept, stopped or deleted without a press**, and a refusal is shown in the server's words;
//   - **the page looks again while anything is working and stops when nothing is**.

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.useRealTimers();
});

const ID = (n: number) => String(n).repeat(32).slice(0, 32);
const CREATIVE: NonNullable<Capabilities["creative"]> = {
  looks: { max: 100, name_chars: 60, text_chars: 600, pictures: 4 },
  director: { available: true, reason: null, judges: true, judge_note: null, directions: { min: 2, max: 4, default: 3 }, rounds: { min: 1, max: 3, default: 2 }, keep: { min: 1, max: 4, default: 3 }, goal_chars: 2000 },
  story: { available: true, reason: null, scenes: { min: 2, max: 8, default: 5 }, seconds: { min: 2, max: 10, default: 4 }, fade: { min: 0.3, max: 1.5, default: 0.8 }, motions: ["push", "drift", "still"], motion_default: "push", idea_chars: 2000 },
};
const caps = (over: Partial<NonNullable<Capabilities["creative"]>> = {}): Capabilities => ({ ...CAPS, creative: { ...CREATIVE, ...over } });
const LOOK: Look = { id: ID(7), name: "Harbour noir", style: "grainy", character: "", pictures: [], created_at: "x", updated_at: "x" };

function entry(over: Partial<DirectorEntry> = {}): DirectorEntry {
  return { id: "r1d1", round: 1, order: 1, title: "Far away at dusk", prompt: "a lighthouse", sent: "a lighthouse. Grainy.", negative: "", parent: null, state: "judged", run_id: ID(1), image_id: ID(2),
    url: `/api/images/${ID(2)}`, thumb_url: `/api/images/${ID(2)}/thumb`, error: null, score: 7, strengths: "good light", problems: "a bit flat", next_prompt: "better", ...over };
}

function session(over: Partial<DirectorSession> = {}): DirectorSession {
  return { id: ID(3), created_at: "2026-12-07T00:00:00Z", updated_at: "2026-12-07T00:00:00Z", goal: "a lighthouse in a storm", options: { directions: 2, rounds: 2, keep: 2, image_model: "", aspect: "16:9", look_id: null },
    status: "done", message: "Made 3 pictures in 2 rounds; the best 2 are shown first.", error: null, round: 2, judges: true, look: null, active: false, best: ["r2d1", "r1d1"],
    entries: [entry(), entry({ id: "r1d2", order: 2, title: "Close in the morning", score: 4, image_id: ID(4), url: `/api/images/${ID(4)}` }), entry({ id: "r2d1", round: 2, order: 1, title: "Far away at dusk (round 2)", score: 9, parent: "r1d1", image_id: ID(5), url: `/api/images/${ID(5)}` })], ...over };
}

function story(over: Partial<StorySession> = {}): StorySession {
  return { id: ID(6), created_at: "x", updated_at: "x", idea: "a keeper and a fox", title: "The keeper and the fox", options: { scenes: 2, seconds: 4, fade: 0.8, motion: "push", image_model: "", aspect: "16:9", look_id: null, music_run_id: null },
    status: "done", message: "The film is 7 seconds long, 2 pictures.", error: null, look: null, active: false,
    scenes: [{ n: 1, title: "The keeper wakes", caption: "Dawn at the light.", prompt: "p", sent: "p", state: "made", run_id: ID(1), image_id: ID(2), url: `/api/images/${ID(2)}`, error: null },
             { n: 2, title: "The fox", caption: "A fox cub.", prompt: "p", sent: "p", state: "made", run_id: ID(3), image_id: ID(4), url: `/api/images/${ID(4)}`, error: null }],
    film: { seconds: 7.2, width: 1280, height: 714, bytes: 2_500_000, music: false, url: `/api/stories/${ID(6)}/film` }, ...over };
}

function sessions(over: Partial<Sessions> = {}): Sessions {
  return { director: [], stories: [], ready: true, error: null, refresh: vi.fn(async () => undefined), anyWorking: false, ...over };
}

function panel(over: Partial<Parameters<typeof DirectorPanel>[0]> = {}, held: Partial<Sessions> = {}) {
  const push = vi.fn();
  const refresh = vi.fn(async () => undefined);
  render(<DirectorPanel hidden={false} caps={caps()} sessions={sessions({ refresh, ...held })} looks={[LOOK]} musicRuns={[]} modelName="Qwen-Image 2.1" imageModel="" aspect="16:9" push={push} {...over} />);
  return { push, refresh };
}

// ---------------------------------------------------------------- the rules
describe("the rules of the forms", () => {
  it("start from the server's own defaults", () => {
    expect(directorDefaults(CREATIVE.director)).toEqual({ goal: "", directions: 3, rounds: 2, keep: 3, lookId: "" });
    expect(storyDefaults(CREATIVE.story)).toEqual({ idea: "", scenes: 5, seconds: 4, fade: 0.8, motion: "push", lookId: "", musicRunId: "" });
  });

  it("send only what was chosen", () => {
    const form = { ...directorDefaults(CREATIVE.director), goal: "  a lighthouse " };
    expect(directorBody(form, "", "16:9")).toEqual({ goal: "a lighthouse", directions: 3, rounds: 2, keep: 3, aspect: "16:9" });
    expect(directorBody({ ...form, lookId: ID(7) }, "z-image", "3:2")).toEqual({ goal: "a lighthouse", directions: 3, rounds: 2, keep: 3, aspect: "3:2", image_model: "z-image", look_id: ID(7) });
    const tale = { ...storyDefaults(CREATIVE.story), idea: " a fox " };
    expect(storyBody(tale, "", "16:9")).toEqual({ idea: "a fox", scenes: 5, seconds: 4, fade: 0.8, motion: "push", aspect: "16:9" });
    expect(storyBody({ ...tale, lookId: ID(7), musicRunId: ID(8) }, "ernie-image", "1:1")).toMatchObject({ image_model: "ernie-image", look_id: ID(7), music_run_id: ID(8) });
  });

  it("say what is missing in the server's words", () => {
    expect(goalProblem("   ", 2000)).toBe("Say what you want a picture of.");
    expect(goalProblem("x".repeat(2001), 2000)).toBe("The goal is 2001 characters; the limit is 2000.");
    expect(goalProblem("ok", 2000)).toBeNull();
    expect(ideaProblem("", 2000)).toBe("Say what the story is about.");
    expect(ideaProblem("y".repeat(2005), 2000)).toBe("The idea is 2005 characters; the limit is 2000.");
    expect(fadeProblem(2, 1)).toBe("The cross-fade (1 s) must be less than half the time a picture is shown (2 s).");
    expect(fadeProblem(4, 0.8)).toBeNull();
  });

  it("work out the film's length as the server does", () => {
    expect(filmSeconds(5, 4, 0.8)).toBeCloseTo(16.8);
    expect(filmSeconds(2, 2, 0.5)).toBe(3.5);
  });

  it("read a session: its rounds, its best pictures in order, how it was scored", () => {
    const s = session();
    expect(roundsOf(s)).toBe(2);
    expect(roundEntries(s, 1).map((e) => e.id)).toEqual(["r1d1", "r1d2"]);
    expect(bestOf(s).map((e) => e.id)).toEqual(["r2d1", "r1d1"]);
    expect(bestOf({ ...s, best: ["r9d9", "r1d2"] }).map((e) => e.id)).toEqual(["r1d2"]); // (an id that is not there is skipped)
    expect(scoreText(entry())).toBe("7 of 10");
    expect(scoreText(entry({ score: null, state: "made" }))).toBe("Not judged");
    expect(scoreText(entry({ score: null, state: "failed" }))).toBe("Not made");
    expect(["planning", "making", "judging", "assembling"].map((x) => isWorking(x as never))).toEqual([true, true, true, true]);
    expect(["done", "failed", "canceled"].map((x) => isWorking(x as never))).toEqual([false, false, false]);
  });
});

// ---------------------------------------------------------------- the Creative director form
describe("Find the picture", () => {
  it("says what will be made, and cannot start without words", () => {
    panel();
    expect(screen.getByText(/That is up to 5 pictures, made by Qwen-Image 2.1\./)).toBeTruthy(); // 3 directions, 2 rounds, 2 go on: 3 + 2
    const start = screen.getByRole("button", { name: "Find the picture" }) as HTMLButtonElement;
    expect(start.disabled).toBe(true);
    fireEvent.change(screen.getByLabelText("What do you want?"), { target: { value: "a lighthouse" } });
    expect(start.disabled).toBe(false);
  });

  it("counts the pictures from the choices", () => {
    panel();
    fireEvent.change(screen.getByLabelText("Directions"), { target: { value: "4" } });
    fireEvent.change(screen.getByLabelText("Rounds"), { target: { value: "3" } });
    expect(screen.getByText(/That is up to 8 pictures/)).toBeTruthy(); // 4 + 2 + 2
    fireEvent.change(screen.getByLabelText("Rounds"), { target: { value: "1" } });
    expect(screen.getByText(/That is up to 4 pictures/)).toBeTruthy();
  });

  it("sends the form with the model and the shape of the Images tab and the look chosen, then clears the words", async () => {
    const started = vi.spyOn(api, "startDirector").mockResolvedValue(session({ status: "planning" }));
    const { refresh } = panel({ imageModel: "z-image", aspect: "3:2", modelName: "Z-Image" });
    fireEvent.change(screen.getByLabelText("What do you want?"), { target: { value: " a lighthouse in a storm " } });
    fireEvent.change(screen.getByLabelText("Look"), { target: { value: ID(7) } });
    expect(screen.getByText(/In the look “Harbour noir”/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Find the picture" }));
    await waitFor(() => expect(started).toHaveBeenCalledWith({ goal: "a lighthouse in a storm", directions: 3, rounds: 2, keep: 3, aspect: "3:2", image_model: "z-image", look_id: ID(7) }));
    await waitFor(() => expect((screen.getByLabelText("What do you want?") as HTMLTextAreaElement).value).toBe(""));
    expect(refresh).toHaveBeenCalled();
  });

  it("shows the server's refusal in its own words and keeps the words typed", async () => {
    vi.spyOn(api, "startDirector").mockRejectedValue(new Error("That look is not there any more."));
    panel();
    fireEvent.change(screen.getByLabelText("What do you want?"), { target: { value: "keep me" } });
    fireEvent.click(screen.getByRole("button", { name: "Find the picture" }));
    expect((await screen.findByRole("alert")).textContent).toBe("That look is not there any more.");
    expect((screen.getByLabelText("What do you want?") as HTMLTextAreaElement).value).toBe("keep me");
  });

  it("says why it cannot work, and does not let a start through", () => {
    panel({ caps: caps({ director: { ...CREATIVE.director, available: false, reason: "The Creative director needs the Prompt builder's Ollama. Set STUDIO_OLLAMA_URL." } }) });
    expect(screen.getByRole("alert").textContent).toMatch(/needs the Prompt builder's Ollama/);
    fireEvent.change(screen.getByLabelText("What do you want?"), { target: { value: "x" } });
    expect((screen.getByRole("button", { name: "Find the picture" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("says when the model cannot judge pictures, before anything is made", () => {
    panel({ caps: caps({ director: { ...CREATIVE.director, judges: false, judge_note: "Ollama's model cannot look at pictures, so the pictures will be made but not judged." } }) });
    expect(screen.getByText(/will be made but not judged/)).toBeTruthy();
  });

  it("is not there for a server that has no Director", () => {
    panel({ caps: CAPS });
    expect(screen.getByText("This server does not have the Director yet.")).toBeTruthy();
  });
});

// ---------------------------------------------------------------- what a session shows
describe("a Creative director session", () => {
  it("shows the best pictures first, ranked, with what the judge said and that it is an opinion", () => {
    panel({}, { director: [session()] });
    const best = screen.getByRole("region", { name: "The best pictures" });
    const names = within(best).getAllByRole("figure").map((figure) => within(figure).getByText(/^\d\./).textContent);
    expect(names).toEqual(["1. Far away at dusk (round 2)", "2. Far away at dusk"]);
    expect(within(best).getByText("9 of 10")).toBeTruthy();
    expect(within(best).getAllByText("Works: good light").length).toBeGreaterThan(0);
    expect(within(best).getByText(/a language model's opinion of each picture, not a measurement/)).toBeTruthy();
  });

  it("shows every round with its pictures, scores and the words that were sent", () => {
    panel({}, { director: [session()] });
    expect(within(screen.getByRole("region", { name: "Round 1" })).getAllByRole("figure")).toHaveLength(2);
    expect(within(screen.getByRole("region", { name: "Round 2" })).getAllByRole("figure")).toHaveLength(1);
    expect(within(screen.getByRole("region", { name: "Round 1" })).getByText("4 of 10")).toBeTruthy();
    expect(screen.getAllByText("a lighthouse. Grainy.").length).toBeGreaterThan(0); // (inside "The words")
    const link = screen.getByRole("link", { name: "Open the picture: Close in the morning" });
    expect(link.getAttribute("href")).toBe(`/api/images/${ID(4)}`);
  });

  it("keeps the best pictures when asked, and says how many", async () => {
    const kept = vi.spyOn(api, "keepBest").mockResolvedValue({ kept: [ID(1), ID(2)] });
    const { push, refresh } = panel({}, { director: [session()] });
    fireEvent.click(screen.getByRole("button", { name: "Keep these" }));
    await waitFor(() => expect(kept).toHaveBeenCalledWith(ID(3)));
    await waitFor(() => expect(push).toHaveBeenCalledWith("info", "Kept 2 pictures in the history."));
    expect(refresh).toHaveBeenCalled();
  });

  it("keeps nothing by itself: finishing shows Keep, it does not press it", () => {
    const kept = vi.spyOn(api, "keepBest");
    panel({}, { director: [session()] });
    expect(kept).not.toHaveBeenCalled();
  });

  it("can be stopped while it works, and deleted", async () => {
    const stopped = vi.spyOn(api, "cancelDirector").mockResolvedValue(session({ status: "canceled" }));
    const deleted = vi.spyOn(api, "deleteDirector").mockResolvedValue({ deleted: ID(3) });
    panel({}, { director: [session({ status: "making", message: "Making 2 directions…", entries: [entry({ state: "making", image_id: null, url: undefined, score: null })], best: [] })] });
    expect(screen.getByRole("status").textContent).toBe("Making 2 directions…");
    fireEvent.click(screen.getByRole("button", { name: "Stop" }));
    await waitFor(() => expect(stopped).toHaveBeenCalledWith(ID(3)));
    fireEvent.click(screen.getByRole("button", { name: /^Delete the session/ }));
    await waitFor(() => expect(deleted).toHaveBeenCalledWith(ID(3)));
  });

  it("has no Stop once it is over", () => {
    panel({}, { director: [session()] });
    expect(screen.queryByRole("button", { name: "Stop" })).toBeNull();
  });

  it("says a failure's reason and what to do, and shows a picture that was not made", () => {
    panel({}, { director: [session({ status: "failed", best: [], message: "No picture could be made.", error: { message: "Ran out of memory while generating.", hint: "See the history for the runs that failed." },
      entries: [entry({ state: "failed", score: null, image_id: null, url: undefined, error: "Ran out of memory while generating." })] })] });
    expect(screen.getByRole("alert").textContent).toBe("Ran out of memory while generating. See the history for the runs that failed.");
    expect(screen.getByText("Not made")).toBeTruthy();
  });

  it("says that pictures were not judged, honestly, when there was no vision model", () => {
    panel({}, { director: [session({ judges: false, best: [], entries: [entry({ score: null, state: "made", strengths: "", problems: "" })], message: "Made 1 picture in 1 round; they were not judged (no vision model)." })] });
    expect(screen.getByText(/these were made but not judged, and only one round was made/)).toBeTruthy();
    expect(screen.getByText("Not judged")).toBeTruthy();
    expect(screen.queryByRole("region", { name: "The best pictures" })).toBeNull();
  });

  it("names the look it was made in", () => {
    panel({}, { director: [session({ look: { id: ID(7), name: "Harbour noir" } })] });
    expect(screen.getByText("Look: Harbour noir")).toBeTruthy();
  });

  it("says when there is nothing yet, and not before the first look", () => {
    panel();
    expect(screen.getByTestId("no-sessions").textContent).toBe("Nothing here yet.");
    cleanup();
    panel({}, { ready: false });
    expect(screen.queryByTestId("no-sessions")).toBeNull();
  });

  it("shows the server's problem with listing sessions", () => {
    panel({}, { error: "The server could not be reached." });
    expect(screen.getAllByRole("alert")[0].textContent).toBe("The server could not be reached.");
  });
});

// ---------------------------------------------------------------- Story to screen
describe("Make a film", () => {
  const openStory = () => fireEvent.click(screen.getByRole("radio", { name: "Make a film" }));

  it("says how long the film will be, and cannot start without a story", () => {
    panel();
    openStory();
    expect(screen.getByText(/The film is about 17 seconds\./)).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Scenes"), { target: { value: "2" } });
    fireEvent.change(screen.getByLabelText("Seconds each"), { target: { value: "3" } });
    expect(screen.getByText(/The film is about 5 seconds\./)).toBeTruthy(); // 2 x 3 - 0.8
    expect((screen.getByRole("button", { name: "Make the film" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(screen.getByLabelText("What is the story?"), { target: { value: "a fox" } });
    expect((screen.getByRole("button", { name: "Make the film" }) as HTMLButtonElement).disabled).toBe(false);
  });

  it("refuses a cross-fade that is too long, before it is sent", () => {
    panel();
    openStory();
    fireEvent.change(screen.getByLabelText("What is the story?"), { target: { value: "a fox" } });
    fireEvent.change(screen.getByLabelText("Seconds each"), { target: { value: "2" } });
    fireEvent.change(screen.getByLabelText("Cross-fade"), { target: { value: "1.2" } });
    expect(screen.getByRole("alert").textContent).toBe("The cross-fade (1.2 s) must be less than half the time a picture is shown (2 s).");
    expect((screen.getByRole("button", { name: "Make the film" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("sends the story with the look, the move and the music chosen", async () => {
    const started = vi.spyOn(api, "startStory").mockResolvedValue(story({ status: "planning", film: null, scenes: [] }));
    const music = makeMusicRun({ id: ID(8), prompt: "ambient piano", tracks: [makeTrack(0)] });
    panel({ musicRuns: [music] });
    openStory();
    fireEvent.change(screen.getByLabelText("What is the story?"), { target: { value: "a keeper and a fox" } });
    fireEvent.change(screen.getByLabelText("Move"), { target: { value: "drift" } });
    fireEvent.change(screen.getByLabelText("Look"), { target: { value: ID(7) } });
    fireEvent.change(screen.getByLabelText("Music"), { target: { value: ID(8) } });
    fireEvent.click(screen.getByRole("button", { name: "Make the film" }));
    await waitFor(() => expect(started).toHaveBeenCalledWith({ idea: "a keeper and a fox", scenes: 5, seconds: 4, fade: 0.8, motion: "drift", aspect: "16:9", look_id: ID(7), music_run_id: ID(8) }));
  });

  it("offers only music that is finished", () => {
    const done = makeMusicRun({ id: ID(8), prompt: "ambient piano", tracks: [makeTrack(0)] });
    const failed = makeMusicRun({ id: ID(9), prompt: "broken", status: "failed", tracks: [] });
    panel({ musicRuns: [done, failed] });
    openStory();
    const options = within(screen.getByLabelText("Music")).getAllByRole("option").map((option) => option.textContent);
    expect(options).toEqual(["None", "ambient piano"]);
  });

  it("shows the finished film with a player and a download, and the scenes with their captions", () => {
    panel({}, { stories: [story()] });
    openStory();
    const card = screen.getByRole("article", { name: "Story: The keeper and the fox" });
    const video = card.querySelector("video") as HTMLVideoElement;
    expect(video.getAttribute("src")).toBe(`/api/stories/${ID(6)}/film`);
    expect(within(card).getByText("7.2 seconds, 1280×714, 2.5 MB.")).toBeTruthy();
    expect(within(card).getByRole("link", { name: "Download the film" }).getAttribute("href")).toBe(`/api/stories/${ID(6)}/film?download=true`);
    expect(within(within(card).getByRole("list", { name: "The scenes" })).getAllByRole("listitem")).toHaveLength(2);
    expect(within(card).getByText("Dawn at the light.")).toBeTruthy();
  });

  it("says a failure's reason and has no film", () => {
    panel({}, { stories: [story({ status: "failed", film: null, message: "The film could not be made.", error: { message: "ffmpeg could not make the film (exit code 1).", hint: "The message is ffmpeg's own." } })] });
    openStory();
    expect(screen.getByRole("alert").textContent).toBe("ffmpeg could not make the film (exit code 1). The message is ffmpeg's own.");
    expect(document.querySelector("video")).toBeNull();
  });

  it("can be stopped and deleted", async () => {
    const stopped = vi.spyOn(api, "cancelStory").mockResolvedValue(story({ status: "canceled" }));
    const deleted = vi.spyOn(api, "deleteStory").mockResolvedValue({ deleted: ID(6) });
    panel({}, { stories: [story({ status: "making", film: null, message: "Making the pictures: 1 of 2…" })] });
    openStory();
    fireEvent.click(screen.getByRole("button", { name: "Stop" }));
    await waitFor(() => expect(stopped).toHaveBeenCalledWith(ID(6)));
    fireEvent.click(screen.getByRole("button", { name: /^Delete the story/ }));
    await waitFor(() => expect(deleted).toHaveBeenCalledWith(ID(6)));
  });

  it("says when there are no stories", () => {
    panel();
    openStory();
    expect(screen.getByTestId("no-sessions").textContent).toBe("No stories yet.");
  });
});

// ---------------------------------------------------------------- looking again while it works
describe("looking at the sessions", () => {
  beforeEach(() => vi.useFakeTimers());

  it("looks once when the tab is shown, and again every two seconds only while something is working", async () => {
    const working = session({ status: "making" });
    const sessionsCall = vi.spyOn(api, "directorSessions").mockResolvedValue([working]);
    vi.spyOn(api, "stories").mockResolvedValue([]);
    const { result } = renderHook(() => useCreativeSessions(true, true));
    await act(async () => { await vi.advanceTimersByTimeAsync(10); });
    expect(sessionsCall).toHaveBeenCalledTimes(1);
    expect(result.current.anyWorking).toBe(true);
    await act(async () => { await vi.advanceTimersByTimeAsync(ACTIVE_MS * 3); });
    expect(sessionsCall.mock.calls.length).toBeGreaterThanOrEqual(4);
    sessionsCall.mockResolvedValue([session()]); // (now it is over)
    await act(async () => { await vi.advanceTimersByTimeAsync(ACTIVE_MS + 10); });
    const settled = sessionsCall.mock.calls.length;
    await act(async () => { await vi.advanceTimersByTimeAsync(ACTIVE_MS * 5); });
    expect(sessionsCall.mock.calls.length).toBe(settled); // not looking at all any more
    expect(result.current.anyWorking).toBe(false);
  });

  it("does not look at all while the tab was never shown and nothing is known to be working, or when the server has no Director", async () => {
    const sessionsCall = vi.spyOn(api, "directorSessions").mockResolvedValue([]);
    vi.spyOn(api, "stories").mockResolvedValue([]);
    renderHook(() => useCreativeSessions(false, true));
    renderHook(() => useCreativeSessions(true, false));
    await act(async () => { await vi.advanceTimersByTimeAsync(ACTIVE_MS * 3); });
    expect(sessionsCall).not.toHaveBeenCalled();
  });

  it("keeps what it had and says so when a look fails", async () => {
    vi.spyOn(api, "directorSessions").mockRejectedValue(new Error("The server could not be reached."));
    vi.spyOn(api, "stories").mockResolvedValue([]);
    const { result } = renderHook(() => useCreativeSessions(true, true));
    await act(async () => { await vi.advanceTimersByTimeAsync(10); });
    expect(result.current.error).toBe("The server could not be reached.");
    expect(result.current.ready).toBe(true);
  });
});
