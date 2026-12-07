import { useState } from "react";
import { api } from "../api";
import {
  bestOf, directorBody, directorDefaults, fadeProblem, filmSeconds, goalProblem, ideaProblem, isWorking, roundEntries, roundsOf, scoreText, storyBody, storyDefaults,
  type DirectorEntry, type DirectorSession, type StorySession,
} from "../creative";
import { lookById, type Look } from "../looks";
import type { Capabilities, MusicRun } from "../types";
import type { Sessions } from "../useCreativeSessions";

// The Director tab (DESIGN.md §54, §56): two things that make many pictures from one idea.
//   Find the picture: say what you want; the studio plans a few different directions, makes a picture of each, has the vision model judge them, goes round again with the best, and shows the
//   best few with what the judge said. The scores are a language model's opinion of a picture and the page says so.
//   Make a film: say what the story is; the studio writes scenes, makes one picture of each in one look, and joins them, with a slow move and a cross-fade, into an MP4, with a track you
//   already made under it if you choose one.
// The server does the work and the page looks at it (useCreativeSessions): a session goes on whether this tab is open or not.

interface Props {
  hidden: boolean;
  caps: Capabilities; // the server's own
  sessions: Sessions;
  looks: readonly Look[];
  musicRuns: readonly MusicRun[]; // finished music runs a film may have under it
  modelName: string; // the image model the pictures are made by (the Images tab's choice), for the words
  imageModel: string; // its id, "" for the studio's own
  aspect: string; // the shape (a preset name both models have), for the pictures
  push: (kind: "info" | "error", text: string) => void;
}

const STATUS_WORDS: Record<string, string> = { planning: "Planning", making: "Making", judging: "Judging", assembling: "Making the film", done: "Done", failed: "Failed", canceled: "Stopped" };
const cut = (text: string, length = 80): string => (text.length > length ? `${text.slice(0, length - 1)}…` : text);

function Badge({ status }: { status: string }) {
  return <span className={`badge badge-${status === "done" ? "done" : status === "failed" ? "failed" : status === "canceled" ? "canceled" : "running"}`}>{STATUS_WORDS[status] ?? status}</span>;
}

function EntryCard({ entry, rank }: { entry: DirectorEntry; rank?: number }) {
  return (
    <figure className={`director-entry state-${entry.state}`} data-entry={entry.id}>
      {entry.url ? (
        <a href={entry.url} target="_blank" rel="noreferrer" aria-label={`Open the picture: ${entry.title}`}>
          <img src={entry.thumb_url ?? entry.url} alt={entry.title} loading="lazy" />
        </a>
      ) : <div className="director-placeholder" aria-hidden="true">{entry.state === "failed" ? "✕" : "…"}</div>}
      <figcaption>
        <strong>{rank ? `${rank}. ` : ""}{entry.title}</strong>
        <span className="director-score" data-score={entry.score ?? ""}>{scoreText(entry)}</span>
        {entry.strengths && <span className="field-hint">Works: {entry.strengths}</span>}
        {entry.problems && <span className="field-hint">Does not: {entry.problems}</span>}
        {entry.error && <span className="field-error">{entry.error}</span>}
        <details>
          <summary>The words</summary>
          <p className="field-hint">{entry.sent}</p>
        </details>
      </figcaption>
    </figure>
  );
}

function DirectorCard({ session, onChanged, push }: { session: DirectorSession; onChanged: () => Promise<void>; push: Props["push"] }) {
  const working = isWorking(session.status);
  const rounds = roundsOf(session);
  const best = bestOf(session);
  const act = async (what: () => Promise<unknown>, failure: string) => {
    try {
      await what();
    } catch (error) {
      push("error", `${failure}: ${(error as Error).message}`);
    }
    await onChanged();
  };
  return (
    <article className="director-card" data-session={session.id} aria-label={`Creative director: ${cut(session.goal, 60)}`}>
      <header className="director-head">
        <Badge status={session.status} />
        <strong>{cut(session.goal, 120)}</strong>
        {session.look && <span className="badge badge-look" title="Every picture is made in this look">Look: {session.look.name}</span>}
        <span className="director-actions">
          {working && <button type="button" className="button small" onClick={() => void act(() => api.cancelDirector(session.id), "Couldn't stop it")}>Stop</button>}
          <button type="button" className="button small ghost" onClick={() => void act(() => api.deleteDirector(session.id), "Couldn't delete it")} aria-label={`Delete the session: ${cut(session.goal, 40)}`}>Delete</button>
        </span>
      </header>
      <p className="director-message" role={working ? "status" : undefined}>{session.message}</p>
      {session.error && <p className="field-error" role="alert">{session.error.message}{session.error.hint ? ` ${session.error.hint}` : ""}</p>}
      {!session.judges && session.status === "done" && <p className="field-hint">Ollama's model cannot look at pictures, so these were made but not judged, and only one round was made.</p>}

      {session.status === "done" && best.length > 0 && (
        <section className="director-best" aria-label="The best pictures">
          <h4>The best {best.length === 1 ? "picture" : `${best.length} pictures`}</h4>
          <div className="director-grid">{best.map((entry, index) => <EntryCard key={entry.id} entry={entry} rank={index + 1} />)}</div>
          <p className="field-hint">The scores are a language model's opinion of each picture, not a measurement. Look for yourself.</p>
          <button type="button" className="button small primary" onClick={() => void act(async () => { const kept = await api.keepBest(session.id); push("info", `Kept ${kept.kept.length} ${kept.kept.length === 1 ? "picture" : "pictures"} in the history.`); }, "Couldn't keep them")}>
            Keep {best.length === 1 ? "it" : "these"}
          </button>
        </section>
      )}

      {Array.from({ length: rounds }, (_, index) => index + 1).map((round) => (
        <section key={round} className="director-round" aria-label={`Round ${round}`}>
          <h4>Round {round}</h4>
          <div className="director-grid">{roundEntries(session, round).map((entry) => <EntryCard key={entry.id} entry={entry} />)}</div>
        </section>
      ))}
    </article>
  );
}

function StoryCard({ story, onChanged, push }: { story: StorySession; onChanged: () => Promise<void>; push: Props["push"] }) {
  const working = isWorking(story.status);
  const act = async (what: () => Promise<unknown>, failure: string) => {
    try {
      await what();
    } catch (error) {
      push("error", `${failure}: ${(error as Error).message}`);
    }
    await onChanged();
  };
  return (
    <article className="director-card" data-story={story.id} aria-label={`Story: ${cut(story.title || story.idea, 60)}`}>
      <header className="director-head">
        <Badge status={story.status} />
        <strong>{story.title || cut(story.idea, 120)}</strong>
        {story.look && <span className="badge badge-look">Look: {story.look.name}</span>}
        <span className="director-actions">
          {working && <button type="button" className="button small" onClick={() => void act(() => api.cancelStory(story.id), "Couldn't stop it")}>Stop</button>}
          <button type="button" className="button small ghost" onClick={() => void act(() => api.deleteStory(story.id), "Couldn't delete it")} aria-label={`Delete the story: ${cut(story.title || story.idea, 40)}`}>Delete</button>
        </span>
      </header>
      <p className="director-message" role={working ? "status" : undefined}>{story.message}</p>
      {story.error && <p className="field-error" role="alert">{story.error.message}{story.error.hint ? ` ${story.error.hint}` : ""}</p>}
      {story.film && (
        <section className="story-film" aria-label="The film">
          <video src={story.film.url} controls preload="metadata" width={story.film.width} height={story.film.height} />
          <p className="field-hint">{story.film.seconds} seconds, {story.film.width}×{story.film.height}{story.film.music ? ", with music" : ""}, {(story.film.bytes / 1_000_000).toFixed(1)} MB.</p>
          <a className="button small primary" href={`${story.film.url}?download=true`} download>Download the film</a>
        </section>
      )}
      <ol className="story-scenes" aria-label="The scenes">
        {story.scenes.map((scene) => (
          <li key={scene.n} data-scene={scene.n} className={`state-${scene.state}`}>
            {scene.url ? <a href={scene.url} target="_blank" rel="noreferrer"><img src={scene.thumb_url ?? scene.url} alt={scene.title} loading="lazy" /></a> : <div className="director-placeholder" aria-hidden="true">{scene.state === "failed" ? "✕" : "…"}</div>}
            <span><strong>{scene.n}. {scene.title}</strong><span className="field-hint">{scene.caption}</span>{scene.error && <span className="field-error">{scene.error}</span>}</span>
          </li>
        ))}
      </ol>
    </article>
  );
}

export function DirectorPanel({ hidden, caps, sessions, looks, musicRuns, modelName, imageModel, aspect, push }: Props) {
  const creative = caps.creative;
  const [section, setSection] = useState<"director" | "story">("director");
  const [directorForm, setDirectorForm] = useState(() => (creative ? directorDefaults(creative.director) : null));
  const [storyForm, setStoryForm] = useState(() => (creative ? storyDefaults(creative.story) : null));
  const [sending, setSending] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  if (!creative || !directorForm || !storyForm) {
    return <div className="tab-panel" role="tabpanel" id="panel-director" aria-labelledby="tab-director" hidden={hidden}><p className="field-hint">This server does not have the Director yet.</p></div>;
  }
  const { director, story } = creative;
  const usable = section === "director" ? director : story;
  const goalIssue = goalProblem(directorForm.goal, director.goal_chars);
  const ideaIssue = ideaProblem(storyForm.idea, story.idea_chars);
  const fadeIssue = fadeProblem(storyForm.seconds, storyForm.fade);

  const start = async () => {
    setSending(true);
    setProblem(null);
    try {
      if (section === "director") await api.startDirector(directorBody(directorForm, imageModel, aspect));
      else await api.startStory(storyBody(storyForm, imageModel, aspect));
      if (section === "director") setDirectorForm({ ...directorForm, goal: "" });
      else setStoryForm({ ...storyForm, idea: "" });
      await sessions.refresh();
    } catch (error) {
      setProblem((error as Error).message);
    } finally {
      setSending(false);
    }
  };

  const lookOptions = (
    <>
      <option value="">None</option>
      {looks.map((look) => <option key={look.id} value={look.id}>{look.name}</option>)}
    </>
  );
  const chosenLook = lookById(looks, section === "director" ? directorForm.lookId : storyForm.lookId);

  return (
    <div className="tab-panel" role="tabpanel" id="panel-director" aria-labelledby="tab-director" hidden={hidden}>
      <div className="segmented" role="radiogroup" aria-label="What to make with the Director">
        <button type="button" role="radio" aria-checked={section === "director"} onClick={() => setSection("director")}>Find the picture</button>
        <button type="button" role="radio" aria-checked={section === "story"} onClick={() => setSection("story")}>Make a film</button>
      </div>

      <section className="director-form" aria-label={section === "director" ? "New Creative director session" : "New story"}>
        {!usable.available && <p className="field-error" role="alert">{usable.reason}</p>}
        {section === "director" ? (
          <>
            <p className="field-hint">Say what you want a picture of. The studio makes {directorForm.directions} different ones, looks at each, and goes round again with the best.</p>
            <div className="field">
              <label htmlFor="director-goal">What do you want?</label>
              <textarea id="director-goal" rows={3} value={directorForm.goal} maxLength={director.goal_chars + 100} placeholder="A lighthouse keeper's kitchen on the last night of a storm" onChange={(e) => setDirectorForm({ ...directorForm, goal: e.target.value })} />
            </div>
            <div className="field-row">
              <label className="field">Directions
                <select value={directorForm.directions} onChange={(e) => setDirectorForm({ ...directorForm, directions: Number(e.target.value) })}>
                  {Array.from({ length: director.directions.max - director.directions.min + 1 }, (_, i) => director.directions.min + i).map((n) => <option key={n} value={n}>{n}</option>)}
                </select>
              </label>
              <label className="field">Rounds
                <select value={directorForm.rounds} onChange={(e) => setDirectorForm({ ...directorForm, rounds: Number(e.target.value) })}>
                  {Array.from({ length: director.rounds.max - director.rounds.min + 1 }, (_, i) => director.rounds.min + i).map((n) => <option key={n} value={n}>{n}</option>)}
                </select>
              </label>
              <label className="field">Show the best
                <select value={directorForm.keep} onChange={(e) => setDirectorForm({ ...directorForm, keep: Number(e.target.value) })}>
                  {Array.from({ length: director.keep.max - director.keep.min + 1 }, (_, i) => director.keep.min + i).map((n) => <option key={n} value={n}>{n}</option>)}
                </select>
              </label>
              <label className="field">Look
                <select value={directorForm.lookId} onChange={(e) => setDirectorForm({ ...directorForm, lookId: e.target.value })}>{lookOptions}</select>
              </label>
            </div>
            <p className="field-hint">That is up to {directorForm.directions + (directorForm.rounds - 1) * Math.max(1, Math.ceil(directorForm.directions / 2))} pictures, made by {modelName}.{director.judges === false && director.judge_note ? ` ${director.judge_note}` : ""}</p>
          </>
        ) : (
          <>
            <p className="field-hint">Say what the story is. The studio writes {storyForm.scenes} scenes, makes a picture of each in one look, and joins them into a film.</p>
            <div className="field">
              <label htmlFor="story-idea">What is the story?</label>
              <textarea id="story-idea" rows={3} value={storyForm.idea} maxLength={story.idea_chars + 100} placeholder="An old lighthouse keeper teaches a lost fox cub to find its way home" onChange={(e) => setStoryForm({ ...storyForm, idea: e.target.value })} />
            </div>
            <div className="field-row">
              <label className="field">Scenes
                <select value={storyForm.scenes} onChange={(e) => setStoryForm({ ...storyForm, scenes: Number(e.target.value) })}>
                  {Array.from({ length: story.scenes.max - story.scenes.min + 1 }, (_, i) => story.scenes.min + i).map((n) => <option key={n} value={n}>{n}</option>)}
                </select>
              </label>
              <label className="field">Seconds each
                <input type="number" min={story.seconds.min} max={story.seconds.max} step={0.5} value={storyForm.seconds} onChange={(e) => setStoryForm({ ...storyForm, seconds: Number(e.target.value) })} />
              </label>
              <label className="field">Cross-fade
                <input type="number" min={story.fade.min} max={story.fade.max} step={0.1} value={storyForm.fade} onChange={(e) => setStoryForm({ ...storyForm, fade: Number(e.target.value) })} />
              </label>
              <label className="field">Move
                <select value={storyForm.motion} onChange={(e) => setStoryForm({ ...storyForm, motion: e.target.value })}>
                  {story.motions.map((motion) => <option key={motion} value={motion}>{{ push: "Slow push in", drift: "Slow drift", still: "Still" }[motion] ?? motion}</option>)}
                </select>
              </label>
              <label className="field">Look
                <select value={storyForm.lookId} onChange={(e) => setStoryForm({ ...storyForm, lookId: e.target.value })}>{lookOptions}</select>
              </label>
              <label className="field">Music
                <select value={storyForm.musicRunId} onChange={(e) => setStoryForm({ ...storyForm, musicRunId: e.target.value })}>
                  <option value="">None</option>
                  {musicRuns.filter((run) => run.status === "done" && run.tracks.length > 0).slice(0, 30).map((run) => <option key={run.id} value={run.id}>{cut(run.prompt, 50)}</option>)}
                </select>
              </label>
            </div>
            <p className="field-hint">The film is about {Math.round(filmSeconds(storyForm.scenes, storyForm.seconds, storyForm.fade))} seconds. Pictures are made by {modelName}; the same look and the same seed run through every scene.</p>
            {fadeIssue && <p className="field-error" role="alert">{fadeIssue}</p>}
          </>
        )}
        {chosenLook && <p className="field-hint">In the look “{chosenLook.name}”: every picture gets its words added.</p>}
        {looks.length === 0 && <p className="field-hint">Looks are made in Options on the Images tab.</p>}
        {problem && <p className="field-error" role="alert">{problem}</p>}
        <div className="director-actions">
          <button type="button" className="button primary" disabled={sending || !usable.available || (section === "director" ? !!goalIssue : !!ideaIssue || !!fadeIssue)} onClick={() => void start()}
            title={section === "director" ? goalIssue ?? undefined : ideaIssue ?? fadeIssue ?? undefined}>
            {sending ? "Starting…" : section === "director" ? "Find the picture" : "Make the film"}
          </button>
          {section === "director" ? !!goalIssue && directorForm.goal.length > 0 && <span className="field-error">{goalIssue}</span> : !!ideaIssue && storyForm.idea.length > 0 && <span className="field-error">{ideaIssue}</span>}
        </div>
      </section>

      {sessions.error && <p className="field-error" role="alert">{sessions.error}</p>}
      <section className="director-sessions" aria-label={section === "director" ? "Creative director sessions" : "Stories"}>
        {section === "director" ? (
          sessions.ready && sessions.director.length === 0 ? <p className="field-hint" data-testid="no-sessions">Nothing here yet.</p>
            : sessions.director.map((session) => <DirectorCard key={session.id} session={session} onChanged={sessions.refresh} push={push} />)
        ) : (
          sessions.ready && sessions.stories.length === 0 ? <p className="field-hint" data-testid="no-sessions">No stories yet.</p>
            : sessions.stories.map((made) => <StoryCard key={made.id} story={made} onChanged={sessions.refresh} push={push} />)
        )}
      </section>
    </div>
  );
}
