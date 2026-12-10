import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ApiError } from "./api";
import { IDLE_REPLY, answersFor, newestDraft, nextReplyState, replying, type Picks, type ReplyState } from "./builder";
import { builderApi } from "./builderApi";
import type { Attachment, BuilderStatus, BuilderTest, ChatInfo, ChatMessage, Detail, Draft, ForKind, Intent, MessageBody, Question, ReplyEvent } from "./builderTypes";

// The state of the Prompt builder's chat (DESIGN.md §37.2): the connection, the chat that is open, the replies being written, and what the page has not sent yet. It lives in
// the panel, which stays mounted when another tab is shown, so a reply goes on being written while you look at Images.
//
// **Replies are kept chat by chat (DESIGN.md §58).** Until 1.32 there was ONE reply state for the whole panel (one reply, one chat, one abort controller), so while a reply was being written
// no other chat could be written in, and a second send would have overwritten the first's state. Now every chat has its own: several replies can be on their way at once, each with its own
// connection, and the server's line (rule 9: one reply is written at a time, the others wait their turn) decides the order. What the open chat shows is the reply of THAT chat; what the
// list shows beside the others is `activity` (writing, waiting, how many ahead) and `unseen` (a reply that came while another chat was open).

export type Api = typeof builderApi;

export interface ReplyProblem {
  message: string;
  hint: string | null;
  code: string | null;
}

export interface Blank {
  for: ForKind;
  detail: Detail;
  project_id: string | null;
  prompt_id: string | null;
}

export const BLANK: Blank = { for: "images", detail: "normal", project_id: null, prompt_id: null };

/** A reply that is on its way in one chat: what it is doing, and the person's message as the page showed it (seq -1) until the server writes it down. */
interface Flight {
  state: ReplyState;
  shown: ChatMessage | null;
}

/** What happened in a chat that was not open when its reply ended, kept until the chat is opened. */
interface Parked {
  problem: ReplyProblem | null;
  stoppedEmpty: boolean;
  unseen: boolean; // a reply came: the list marks the chat until it is opened
}

export interface SendInput {
  text?: string;
  picks?: Picks;
  questions?: Question[];
  intent?: Intent;
  draft?: Draft | null; // the draft as the person has it now, when they edited it
  think?: boolean | null;
  similar?: boolean;
  exclude?: string[];
  runId?: string | null;
  retry?: boolean;
  redo?: boolean;
}

const problemOf = (error: unknown): ReplyProblem => {
  if (error instanceof ApiError) return { message: error.message, hint: error.hint, code: error.code };
  return { message: "Something went wrong.", hint: null, code: null };
};

/** How often, and how far apart, an early Stop is tried again: about a second in all. */
export const STOP_TRIES = 8;
export const STOP_RETRY_MS = 150;

const firstWords = (text: string): string => text.split(/\s+/).filter(Boolean).slice(0, 12).join(" ").slice(0, 60);

export function useBuilder(api: Api = builderApi, onChanged: () => void = () => undefined) {
  const [status, setStatus] = useState<BuilderStatus | null>(null);
  const [statusProblem, setStatusProblem] = useState<string | null>(null);
  const [test, setTest] = useState<BuilderTest | null>(null);
  const [testing, setTesting] = useState(false);
  const [unloading, setUnloading] = useState(false);

  const [chat, setChatState] = useState<ChatInfo | null>(null); // null: a new chat that has not been made yet (it is made with its first message)
  const [blank, setBlank] = useState<Blank>(BLANK);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [pending, setPending] = useState<Attachment[]>([]);
  const [preferences, setPreferences] = useState(0);
  const [opening, setOpening] = useState(false);
  const [openProblem, setOpenProblem] = useState<string | null>(null);

  // the replies that are on their way, by chat: what each shows, and the person's words as the page showed them before the server confirmed them (a reply that still waits its turn is not
  // written down yet, so opening its chat again must still show what was asked). A ref holds the same, so that what runs after an `await` sees the replies as they are now.
  const flightsRef = useRef<Record<string, Flight>>({});
  const [flights, setFlights] = useState<Record<string, Flight>>({});
  const flightsNow = useCallback((change: (all: Record<string, Flight>) => Record<string, Flight>) => { flightsRef.current = change(flightsRef.current); setFlights(flightsRef.current); }, []);
  // what happened in a chat that was not open when its reply ended: a reply that came (to be marked, and read when the chat is opened) or one that failed (its words are told when it is opened)
  const parkedRef = useRef<Record<string, Parked>>({});
  const [parked, setParkedState] = useState<Record<string, Parked>>({});
  const parkedNow = useCallback((change: (all: Record<string, Parked>) => Record<string, Parked>) => { parkedRef.current = change(parkedRef.current); setParkedState(parkedRef.current); }, []);
  const [problem, setProblem] = useState<ReplyProblem | null>(null); // of the chat that is open
  const [stoppedEmpty, setStoppedEmpty] = useState(false); // Stop was pressed before anything had been written: there is nothing to keep, and the chat says so
  const [picking, setPicking] = useState(false); // a picture is on its way up
  const [edited, setEdited] = useState<Draft | null>(null); // the prompt so far, as the person has changed it by hand and not yet sent

  const viewing = useRef<string | null>(null);
  const current = useRef<ChatInfo | null>(null); // the open chat as of now, not as of the last drawing: a loop that attaches several pictures must see the chat the first one made
  const [primed, setPrimed] = useState<{ intent: Intent; runId: string | null } | null>(null); // what the next message is: a Refine or a Help me write, until it is sent
  const controllers = useRef(new Map<string, AbortController>()); // one connection for each reply that is on its way
  const setChat = useCallback((next: ChatInfo | null) => { current.current = next; setChatState(next); }, []);
  const changed = useRef(onChanged);
  changed.current = onChanged;

  // ------------------------------------------------------------------ the connection
  const refreshStatus = useCallback(async () => {
    try {
      setStatus(await api.status());
      setStatusProblem(null);
    } catch (error) {
      setStatusProblem(problemOf(error).message);
    }
  }, [api]);

  const runTest = useCallback(async () => {
    setTesting(true);
    try {
      setTest(await api.test());
      await refreshStatus();
    } catch (error) {
      setStatusProblem(problemOf(error).message);
    } finally {
      setTesting(false);
    }
  }, [api, refreshStatus]);

  const unload = useCallback(async (): Promise<{ ok: boolean; message: string }> => {
    setUnloading(true);
    try {
      const done = await api.unload();
      return { ok: true, message: done.unloaded.length ? `Asked Ollama to unload ${done.unloaded.join(" and ")} from memory.` : "Nothing was loaded." };
    } catch (error) {
      return { ok: false, message: problemOf(error).message };
    } finally {
      setUnloading(false);
    }
  }, [api]);

  useEffect(() => {
    void refreshStatus();
  }, [refreshStatus]);

  // ------------------------------------------------------------------ opening and starting chats
  const startNew = useCallback((over: Partial<Blank> = {}) => {
    viewing.current = null;
    setChat(null);
    setPrimed(null);
    setStoppedEmpty(false);
    setBlank({ ...BLANK, ...over });
    setMessages([]);
    setPending([]);
    setPreferences(0);
    setOpenProblem(null);
    setProblem(null);
    setEdited(null);
  }, [setChat]);

  const open = useCallback(async (id: string) => {
    setOpening(true);
    setOpenProblem(null);
    try {
      const before = parkedRef.current[id];
      let full = await api.getChat(id);
      viewing.current = id;
      // a reply that ended while the chat was being read may not be in what was read: take the chat as it is now (once)
      if (parkedRef.current[id] !== before) full = await api.getChat(id);
      const held = parkedRef.current[id];
      const unconfirmed = flightsRef.current[id]?.shown; // the person's words, if the server has not written them down yet (their reply still waits its turn)
      setChat(full.chat);
      setPrimed(null);
      setStoppedEmpty(held?.stoppedEmpty ?? false);
      setMessages(unconfirmed && unconfirmed.seq === -1 ? [...full.messages, unconfirmed] : full.messages);
      setPending(full.pending);
      setPreferences(full.preferences);
      setProblem(held?.problem ?? null); // what went wrong with a reply that ended while another chat was open
      setEdited(null);
      if (held) parkedNow(({ [id]: _seen, ...rest }) => rest);
    } catch (error) {
      setOpenProblem(problemOf(error).message);
    } finally {
      setOpening(false);
    }
  }, [api, parkedNow]);

  /** The chat to write in: the open one, or a new one made now from what the blank chat has chosen. */
  const ensureChat = useCallback(async (title: string): Promise<ChatInfo> => {
    if (current.current) return current.current;
    const made = await api.createChat({ title, for: blank.for, detail: blank.detail, project_id: blank.project_id, prompt_id: blank.prompt_id });
    viewing.current = made.id;
    setChat(made);
    changed.current();
    return made;
  }, [api, blank, setChat]);

  // ------------------------------------------------------------------ a reply
  const send = useCallback(async (input: SendInput = {}) => {
    const text = (input.text ?? "").trim();
    let target: ChatInfo;
    try {
      target = await ensureChat(firstWords(text) || "New chat");
    } catch (error) {
      setProblem(problemOf(error));
      return;
    }
    const questions = input.questions ?? [];
    const answers = answersFor(input.picks ?? {}, questions);
    // a chat opened by Refine or Help me write: its first plain message is that (the person's words are what is wrong, or what should change)
    // (the run it is about goes with whatever the first message is; the intent is replaced only when the person left it a plain message)
    const via = !input.retry && (input.intent ?? "message") === "message" ? primed : null;
    const intent = via?.intent ?? input.intent ?? "message";
    const runId = input.runId ?? (input.retry ? null : primed?.runId) ?? null;
    const body: MessageBody = input.retry
      ? { retry: true, ...(input.redo ? { redo: true } : {}), ...(input.exclude ? { exclude: input.exclude } : {}) }
      : {
          text, answers, intent, think: input.think ?? null, attachments: pending.map((a) => a.id), similar: input.similar ?? true,
          exclude: input.exclude ?? [], ...(input.draft ? { draft: input.draft } : {}), ...(runId ? { run_id: runId } : {}),
        };
    if (flightsRef.current[target.id]) return; // this chat has a reply on its way: the server allows one in a chat, and the composer of the chat does not offer a second
    if (!input.retry) setPrimed(null);
    setStoppedEmpty(false);
    setEdited(null); // what was edited goes with this message, and the model's answer is the new draft
    let shown: ChatMessage | null = null;
    if (input.retry) {
      setProblem(null);
      if (input.redo) setMessages((all) => (all[all.length - 1]?.role === "assistant" ? all.slice(0, -1) : all));
    } else {
      // the person's words are on the screen at once, with the answers they chose; the server confirms them with `start`
      const questionOf = new Map(questions.map((q) => [q.id, q.text]));
      shown = {
        seq: -1, role: "user", text, model: null, created_at: new Date().toISOString(), attachments: pending,
        content: { answers: answers.map((a) => ({ id: a.id, question: questionOf.get(a.id) ?? a.id, mode: a.mode, chips: a.chips ?? [] })), intent, draft: input.draft ?? null, think: input.think ?? null },
      };
      const typed = shown;
      setMessages((all) => [...all, typed]);
      setPending([]);
      setProblem(null);
    }
    const controller = new AbortController();
    controllers.current.set(target.id, controller);
    flightsNow((all) => ({ ...all, [target.id]: { state: { ...IDLE_REPLY, phase: "working" }, shown } }));
    parkedNow(({ [target.id]: _old, ...rest }) => rest); // a chat that is written in again has nothing parked
    let finished = false;
    const here = () => viewing.current === target.id;
    const flightOf = (change: (flight: Flight) => Flight) => flightsNow((all) => (all[target.id] ? { ...all, [target.id]: change(all[target.id]) } : all));
    const park = (what: Parked) => parkedNow((all) => ({ ...all, [target.id]: what }));
    const onEvent = (event: ReplyEvent) => {
      if (event.name === "result" || event.name === "stopped") {
        finished = true;
        if (here()) {
          const message = event.message;
          if (message) setMessages((all) => [...all.filter((m) => m.seq !== message.seq), message]);
          setStoppedEmpty(event.name === "stopped" && !message);
          if (event.chat) setChat(event.chat);
        } else {
          park({ problem: null, stoppedEmpty: event.name === "stopped" && !event.message, unseen: true }); // the chat is marked in the list, and read from the server when it is opened
        }
        changed.current();
      } else if (event.name === "error") {
        finished = true;
        const why = { message: event.message, hint: event.hint, code: event.code };
        if (here()) setProblem(why);
        else park({ problem: why, stoppedEmpty: false, unseen: true });
      } else {
        if (event.name === "start") {
          flightOf((flight) => ({ ...flight, shown: flight.shown ? { ...flight.shown, seq: event.seq } : null }));
          if (here()) setMessages((all) => all.map((m) => (m.seq === -1 ? { ...m, seq: event.seq } : m)));
        }
        flightOf((flight) => ({ ...flight, state: nextReplyState(flight.state, event) })); // this chat's own, whichever chat is open
      }
    };
    try {
      await api.send(target.id, body, onEvent, controller.signal);
      if (!finished && !controller.signal.aborted) {
        // the stream ended without an ending: ask the server what it has
        const lost = { message: "The connection was lost before the reply finished.", hint: "Retry sends your message again.", code: "connection_lost" };
        if (here()) {
          await open(target.id);
          setProblem(lost);
        } else {
          park({ problem: lost, stoppedEmpty: false, unseen: true });
        }
      }
    } catch (error) {
      if (!(error instanceof DOMException && error.name === "AbortError")) {
        if (here()) {
          setProblem(problemOf(error));
          if (error instanceof ApiError && error.status === 0) await open(target.id);
        } else {
          park({ problem: problemOf(error), stoppedEmpty: false, unseen: true });
        }
      }
    } finally {
      if (controllers.current.get(target.id) === controller) controllers.current.delete(target.id);
      flightsNow(({ [target.id]: _done, ...rest }) => rest);
    }
  }, [api, ensureChat, flightsNow, open, parkedNow, pending, primed]);

  const prime = useCallback((intent: Intent, runId: string | null = null) => setPrimed({ intent, runId }), []);

  const retry = useCallback(() => send({ retry: true }), [send]);

  // Stop is on screen from the moment Send is pressed, a little before the server has the reply on its list: a Stop in that gap is answered "no reply", and is tried again
  // for a moment while the reply is still being waited for, rather than lost (the reply would go on to the end).
  const stop = useCallback(async () => {
    const target = current.current;
    if (!target) return;
    for (let attempt = 0; attempt < STOP_TRIES; attempt++) {
      try {
        await api.stopReply(target.id);
        return;
      } catch (error) {
        const tooEarly = error instanceof ApiError && error.code === "no_reply";
        if (!tooEarly || !controllers.current.has(target.id)) return; // nothing was being written any more, or something else is wrong: there is nothing more to do
        await new Promise((resolve) => setTimeout(resolve, STOP_RETRY_MS));
      }
    }
  }, [api]);

  // a page that is closed (or an app that goes away) closes the connections, which stops the replies and keeps none of them
  useEffect(() => () => { controllers.current.forEach((controller) => controller.abort()); }, []);

  // ------------------------------------------------------------------ pictures (criterion 244)
  const attach = useCallback(async (source: { file: Blob; name?: string } | { imageId: string }) => {
    setPicking(true);
    try {
      const target = await ensureChat("New chat");
      const added = "file" in source ? await api.attachFile(target.id, source.file, source.name) : await api.attachImage(target.id, source.imageId);
      setPending((all) => [...all, added]);
      return null;
    } catch (error) {
      return problemOf(error).message;
    } finally {
      setPicking(false);
    }
  }, [api, ensureChat]);

  const unattach = useCallback(async (id: string) => {
    setPending((all) => all.filter((a) => a.id !== id));
    try {
      await api.removeAttachment(id);
    } catch {
      /* it was gone already */
    }
  }, [api]);

  // ------------------------------------------------------------------ the chat's own settings
  const change = useCallback(async (fields: { title?: string; for?: ForKind; detail?: Detail; project_id?: string | null; prompt_id?: string | null }) => {
    if (!chat) {
      setBlank((b) => ({ ...b, ...(fields.for ? { for: fields.for } : {}), ...(fields.detail ? { detail: fields.detail } : {}), ...("project_id" in fields ? { project_id: fields.project_id ?? null } : {}),
        ...("prompt_id" in fields ? { prompt_id: fields.prompt_id ?? null } : {}) }));
      return null;
    }
    try {
      const updated = await api.patchChat(chat.id, fields);
      setChat(updated);
      changed.current();
      return null;
    } catch (error) {
      return problemOf(error).message;
    }
  }, [api, chat]);

  const draft = useMemo(() => newestDraft(messages), [messages]);
  const replyHere = (chat && flights[chat.id]?.state) || IDLE_REPLY; // the reply of the chat that is open
  const activity = useMemo(() => Object.fromEntries(Object.entries(flights).map(([id, flight]) => [id, flight.state])), [flights]); // every chat's reply, for the list
  const unseen = useMemo(() => new Set(Object.entries(parked).filter(([, what]) => what.unseen).map(([id]) => id)), [parked]);

  return {
    status, statusProblem, refreshStatus, test, testing, runTest, unloading, unload,
    chat, blank, messages, pending, preferences, opening, openProblem, draft, stoppedEmpty,
    reply: replyHere, replying: replying(replyHere), writing: Object.keys(flights).length > 0, activity, unseen, problem, picking,
    editedDraft: edited, setEdited, startNew, open, send, retry, stop, attach, unattach, change, setProblem, primed, prime,
  };
}

export type BuilderState = ReturnType<typeof useBuilder>;
