import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api";
import { isWorking, type DirectorSession, type StorySession } from "./creative";

// The Creative director's sessions and Story to screen's stories, as the server holds them (DESIGN.md §54, §56). They are advanced by the server, one step at a time, so the page only has to look:
// once when the tab is shown, and then every `ACTIVE_MS` while any of them is working (a quick look at a few small documents), whichever tab is open (so that the Director's tab can show
// that something is going on), and not at all while they are all finished. A press (start, cancel, delete) asks again at once.

export const ACTIVE_MS = 2000;

export interface Sessions {
  director: DirectorSession[];
  stories: StorySession[];
  ready: boolean; // the first look has been had
  error: string | null;
  refresh: () => Promise<void>;
  anyWorking: boolean;
}

export function useCreativeSessions(shown: boolean, enabled: boolean): Sessions {
  const [director, setDirector] = useState<DirectorSession[]>([]);
  const [stories, setStories] = useState<StorySession[]>([]);
  const [ready, setReady] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  const refresh = useCallback(async () => {
    try {
      const [sessions, made] = await Promise.all([api.directorSessions(), api.stories()]);
      if (!alive.current) return;
      setDirector(sessions);
      setStories(made);
      setError(null);
    } catch (problem) {
      if (alive.current) setError((problem as Error).message);
    } finally {
      if (alive.current) setReady(true);
    }
  }, []);

  const anyWorking = director.some((session) => isWorking(session.status)) || stories.some((story) => isWorking(story.status));
  useEffect(() => {
    if (!shown || !enabled) return undefined;
    void refresh();
    return undefined;
  }, [shown, enabled, refresh]);
  useEffect(() => {
    if (!enabled || !anyWorking) return undefined;
    const timer = window.setInterval(() => void refresh(), ACTIVE_MS);
    return () => window.clearInterval(timer);
  }, [enabled, anyWorking, refresh]);

  return { director, stories, ready, error, refresh, anyWorking };
}
