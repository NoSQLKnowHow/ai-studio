import { useCallback, useEffect, useMemo, useReducer, useRef, useState } from "react";
import { EngineTitlesContext } from "./EngineTitlesContext";
import { ImageModelNamesContext, type ImageModelNames } from "./ImageModelNamesContext";
import { capsForModel, chosenModel, comparisonModels, modelsOf } from "./imagemodels";
import { lookById, type Look } from "./looks";
import { beforeAfter } from "./photolab";
import { useCreativeSessions } from "./useCreativeSessions";
import { engineTitlesOf } from "./loadProgress";
import { ApiError, api } from "./api";
import { Header } from "./components/Header";
import { MusicPanel } from "./components/MusicPanel";
import { Tabs, panelId, tabId } from "./components/Tabs";
import { BinnedItemsCard, type BinnedItemHandlers } from "./components/BinnedItemsCard";
import { ConfirmCancel, ConfirmDelete, ConfirmDeleteItem, ConfirmEmptyBin, Lightbox, cardReuseButton, type ItemAsk, type ViewerNotice } from "./components/Dialogs";
import { ConnectionBanner, QueueBar, Toasts } from "./components/Feedback";
import { EmptyHistory, FilterBar, focusFilterBar } from "./components/FilterBar";
import { DirectorPanel } from "./components/DirectorPanel";
import { LooksDialog, type LookPicture } from "./components/LooksDialog";
import { OptionsDrawer } from "./components/OptionsDrawer";
import { ProjectsDialog } from "./components/ProjectsDialog";
import type { ProjectControls } from "./components/ProjectMenu";
import { PromptBar } from "./components/PromptBar";
import { RunCard } from "./components/RunCard";
import { UpscalePicture } from "./components/UpscalePicture";
import { Tray } from "./components/Tray";
import { BuilderPanel, type BuilderCommand, type HistoryPicture } from "./components/BuilderPanel";
import { VectorPanel } from "./components/VectorPanel";
import { VectorViewer } from "./components/VectorViewer";
import { VideoPanel } from "./components/VideoPanel";
import { VideoViewer } from "./components/VideoViewer";
import { CompareBar } from "./components/CompareBar";
import { CompareView } from "./components/CompareView";
import { MoreLikeThisDialog, type MoreLikeThisTarget } from "./components/MoreLikeThisDialog";
import { basketReplaceFirst, basketSwap, basketToggle, cut, resolveBasketItem, variationRequest, type Basket, type ComparePicture, type MoreLikeThisAsk } from "./variations";
import { enlargeFailedText, enlargedText, fourKFailedText, fourKMadeText, saveBlob, upscaleFailedText, upscaledText } from "./fourk";
import {
  binContents, binnedText, emptiedText, filedText, itemBinnedText, itemDeletedText, itemRestoredText, leftTheViewText, movedText, restoredText, takenOutText,
  unkeptText, type BinContents, type ItemRef, type ViewScope,
} from "./format";
import {
  NO_FILTER, NO_PROJECT, canBin, countsScope, filterKey, hasSearchOrFilters, isDefault, matches, readFilter, saveFilter, showsWorking, visibleRuns, watchWorking, withFamily, withProject, withoutSearch,
  working, type HistoryFilter, type TabKind,
} from "./history";
import { AnnotationsContext } from "./annotations";
import { useAnnotationActions } from "./useAnnotationActions";
import { copyText, useNow, useToasts } from "./hooks";
import { PICTURES_ON_IMAGES_TAB, STILL_UPSCALING, takePictures } from "./paste";
import { useCopyVectorSvg } from "./useCopyVectorSvg";
import { usePicturePaste } from "./usePicturePaste";
import type { ModelAction } from "./model";
import { readTab, saveTab, type TabId } from "./music";
import { SpeechPanel } from "./components/SpeechPanel";
import { createEmitter } from "./emitter";
import { speechApi } from "./speechApi";
import type { ReadingPieceEvent, SpeechJob } from "./speechTypes";
import {
  MOVED_NOTE,
  PROMPT_KEY,
  browserStore,
  buildEditRequest,
  buildRequest,
  changeModel as chooseImageModel, // (the page already has a `changeModel`: the Header's Load and Unload)
  defaultOptions,
  draftRequest,
  isAutoSize,
  largerRequest,
  loadOptions,
  moveSavedSquare,
  optionsFromRun,
  optionsProblem,
  randomSeed,
  retryRequest,
  saveOptions,
  type Options,
  type Scale,
} from "./options";
import { initialState, reducer } from "./store";
import { edgeOfRun, editCost, followedPosition, inputRefs, insertReference, localEditFor, shapeFromForRequest, submitBlock, type KnownImage } from "./tray";
import {
  isImageRun, isMusicRun, isSpeechRun, isVectorRun, isVideoRun, type BinnedImage, type BinnedTrack, type BinnedVectorItem, type CreateRunBody, type Facets, type FourKTarget, type ImageInfo, type ImageRun,
  type Capabilities, type MusicRun, type Project, type Run, type VideoRun,
} from "./types";
import { VECTOR_PNG_RANGE, pngRange } from "./vector";
import { pictureChoices, type AnimateRequest } from "./video";
import { useEventStream } from "./useEvents";
import { useTray } from "./useTray";
import { PromptLinksContext, type PromptLinks } from "./promptLinks";
import { refOf, usePromptUse, type FromPrompt } from "./usePromptUse";
import { viewerItems, viewerKnown } from "./viewer";

const NO_PROJECTS: Project[] = []; // the list of projects before it has arrived: one array, so nothing re-renders for a new empty one
const NO_FACETS: Record<TabKind, { model: string | null; size: string | null }> = { image: { model: null, size: null }, music: { model: null, size: null }, vector: { model: null, size: null }, speech: { model: null, size: null }, video: { model: null, size: null } };
// The three calls that send one picture, track or version to the bin, take it out again, and delete it for good (DESIGN.md §33.3, §35.4). One table, so that the
// handlers below are the same for all three and a new kind of item is a new row.
const ITEM_API = {
  image: { bin: api.binPicture, restore: api.restorePicture, remove: api.deletePicture },
  track: { bin: api.binTrack, restore: api.restoreTrack, remove: api.deleteTrack },
  vector: { bin: api.binVector, restore: api.restoreVector, remove: api.deleteVector },
} as const;
const EMPTY_BIN: BinContents = { image: { runs: 0, items: 0 }, music: { runs: 0, items: 0 }, vector: { runs: 0, items: 0 } }; // what is in the bin before the counts have arrived

function prefersReducedMotion(): boolean {
  return window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false;
}

export default function App() {
  const [state, dispatch] = useReducer(reducer, initialState);
  const store = useMemo(browserStore, []);
  const [options, setOptions] = useState<Options | null>(null);
  const [prompt, setPrompt] = useState(() => store.get(PROMPT_KEY) ?? "");
  const [startupError, setStartupError] = useState<string | null>(null);
  const [optionsOpen, setOptionsOpen] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [formProblem, setFormProblem] = useState<string | null>(null);
  // `binned`: the viewer is on the run's pictures that are in the bin (DESIGN.md §33.1), not on the run's own: read-only, and its places are theirs
  const [lightbox, setLightbox] = useState<{ runId: string; index: number; notice?: ViewerNotice; binned?: boolean } | null>(null);
  const [pendingItem, setPendingItem] = useState<ItemAsk | null>(null); // a picture or track the person is being asked about deleting (§33.1)
  const lightboxOpen = useRef(false); // read when a request made from the viewer is answered, which may be after it closed
  useEffect(() => {
    lightboxOpen.current = lightbox !== null;
  }, [lightbox]);
  // More like this (DESIGN.md §43.3): what the dialog was opened for, the server's words if it refused, and whether a request is out
  const [moreTarget, setMoreTarget] = useState<MoreLikeThisTarget | null>(null);
  const [moreError, setMoreError] = useState<string | null>(null);
  const [moreMaking, setMoreMaking] = useState(false);
  // The compare basket (§43.5): two pictures at most, from any runs. It lives here and is gone on a reload. `replaceOffered`: a full basket refused a third picture, so the viewer offers
  // to put it in place of the first; `comparing`: the compare view is open.
  const [basket, setBasket] = useState<Basket>([]);
  const [replaceOffered, setReplaceOffered] = useState(false);
  const [comparing, setComparing] = useState(false);
  // The viewer of a Vector run's versions (DESIGN.md §35.2). `binned`: it is on the versions that are in the bin (the Deleted view), read-only, and its places are theirs.
  const [vectorView, setVectorView] = useState<{ runId: string; index: number; notice?: ViewerNotice; binned?: boolean } | null>(null);
  const vectorViewOpen = useRef(false);
  useEffect(() => {
    vectorViewOpen.current = vectorView !== null;
  }, [vectorView]);
  const [pendingDelete, setPendingDelete] = useState<Run | null>(null);
  const [pendingEmptyBin, setPendingEmptyBin] = useState(false); // the "Empty the bin?" question is open (DESIGN.md §30.1)
  const [pendingCancel, setPendingCancel] = useState<Run | null>(null);
  const inFlight = useRef(new Set<string>()); // "cancel:<id>" / "keep:<id>": one request per control at a time
  const [making4k, setMaking4k] = useState<ReadonlySet<string>>(new Set()); // images whose 4K copy is being made (DESIGN.md §27)
  const [enlarging, setEnlarging] = useState<ReadonlySet<string>>(new Set()); // images being enlarged with the upscaler model (DESIGN.md §28)
  const [upscaling, setUpscaling] = useState(false); // a picture from the computer is being upscaled (DESIGN.md §27.9)
  const [loadingOlder, setLoadingOlder] = useState(false);
  const [modelBusy, setModelBusy] = useState(false); // a Load or Unload request is on its way (DESIGN.md §25)
  const [tab, setTab] = useState<TabId>(() => readTab(store)); // Images, Music, Vector or Prompt builder (DESIGN.md §26.1, §31.12.8, §37.2), remembered
  const [builderWorking, setBuilderWorking] = useState(false); // a reply is being written: the dot on the Prompt builder tab
  const [videoView, setVideoView] = useState<string | null>(null); // the clip open in the viewer, by run id (DESIGN.md §46.11)
  const [animate, setAnimate] = useState<AnimateRequest | null>(null); // Animate this: a picture for the Video tab to start from, a new request each time (§46.11)
  const videoPaste = useRef<((files: File[]) => void) | null>(null); // the Video tab's way of taking a picture that is pasted
  const [speechEngine, setSpeechEngine] = useState<string | null>(null); // the engine the Speech tab shows: the header's Load and Unload act on it (DESIGN.md §38.2)
  const speechJobs = useRef(createEmitter<SpeechJob>()).current; // `speech.job` events, for the Speech tab to hear when a sample is made
  const speechPieces = useRef(createEmitter<ReadingPieceEvent>()).current; // `reading.piece` events, for the player to hear that a piece of a reading is made
  // the reading open in the player. `turn` counts the presses of Listen: pressing it again on the reading that is open opens it again at its place and plays (what the button says)
  const [listening, setListening] = useState<{ id: string; turn: number } | null>(null);
  const [builderTick, setBuilderTick] = useState(0); // another page changed a prompt, chat or preference
  const [builderCommand, setBuilderCommand] = useState<BuilderCommand | null>(null); // something for the Prompt builder to do: open a prompt, refine a picture, help write an edit
  const [fromPrompt, setFromPrompt] = useState<FromPrompt | null>(null); // the saved prompt the Images prompt box came from: the next Generate carries it (DESIGN.md §37.3 rule 3)
  const builderAttach = useRef<((files: File[]) => void) | null>(null); // the chat's way of taking pictures that are pasted
  const [sharedFilter, setSharedFilter] = useState<HistoryFilter>(() => readFilter(store)); // Show, Project, the search and the dates, for every tab (DESIGN.md §29, §45.4 rule 7); Show and Project are remembered
  // The Model and the Size are each tab's own (§45.4 rule 7): a model of the Images tab is not a model of the Music tab. They are not remembered (rule 8).
  const [facetChoice, setFacetChoice] = useState<Record<TabKind, { model: string | null; size: string | null }>>(NO_FACETS);
  const [facets, setFacets] = useState<Record<TabKind, Facets | null>>({ image: null, music: null, vector: null, speech: null, video: null }); // what the Model and Size drop-downs offer, by tab
  const [filterProblem, setFilterProblem] = useState<string | null>(null); // why the filtered list could not be loaded
  const [managingProjects, setManagingProjects] = useState(false); // the Manage projects dialog is open (DESIGN.md §32.1)
  const [loadOlderFailed, setLoadOlderFailed] = useState(false);
  const { toasts, push, dismiss } = useToasts();
  const now = useNow(30_000);
  // what the tab being looked at is called in the counts (`Counts` has a key for each)
  const tabKind: TabKind = tab === "music" ? "music" : tab === "vector" ? "vector" : tab === "speech" ? "speech" : tab === "video" ? "video" : "image"; // (the Prompt builder has no history of runs: it shows nothing of this)
  // The filter of the tab being looked at: what every tab shares, with this tab's own Model and Size (DESIGN.md §45.4 rule 7). Everything below reads this one.
  const filter = useMemo<HistoryFilter>(() => ({ ...sharedFilter, model: facetChoice[tabKind].model, size: facetChoice[tabKind].size }), [sharedFilter, facetChoice, tabKind]);
  const promptRef = useRef<HTMLTextAreaElement>(null);
  const caretKnown = useRef(false); // the prompt has been focused at least once, so its caret means something
  const { caps: serverCaps, status } = state;
  // The studio's capabilities are the studio's own model's; the Images tab works from them fitted to the image model that is chosen (DESIGN.md §52.6): its sizes, steps and guidance stand where
  // Qwen-Image 2.1's were, and Edit leaves the modes when it cannot edit. Every other tab keeps `serverCaps`, which is what the server said.
  const caps = useMemo(() => (serverCaps && options ? capsForModel(serverCaps, options.imageModel) : serverCaps), [serverCaps, options?.imageModel]); // eslint-disable-line react-hooks/exhaustive-deps
  const modelNames = useMemo<ImageModelNames>(() => Object.fromEntries(modelsOf(serverCaps ?? ({} as Capabilities)).map((model) => [model.id, model.name])), [serverCaps]);
  const tray = useTray(caps);
  const version = status?.version;
  const describeReady = !!serverCaps?.builder.configured && serverCaps.builder.vision !== false;
  const describeNote = !serverCaps?.builder.configured ? "Describing a look needs the Prompt builder's Ollama (set STUDIO_OLLAMA_URL)."
    : serverCaps.builder.vision === false ? "Ollama's model cannot look at pictures. Set STUDIO_OLLAMA_VISION_MODEL to one that can." : null;
  // The history is filtered on the server. The store keeps one "view" per filter (which pages have arrived, and where the next starts)
  // over one shared cache of runs; `visible` is what the chosen filter shows, and each tab takes its own kind from it.
  const key = filterKey(filter);
  const view = state.views[key];
  const runsReady = !!view?.ready;
  const more = !!view?.nextBefore;
  const visible = useMemo(() => visibleRuns(state.runs, state.order, view, filter), [state.runs, state.order, view, filter]);
  // Each tab shows only its own runs (DESIGN.md §26.1); the queue they share is on all three.
  const imageRuns = useMemo(() => visible.filter(isImageRun), [visible]);
  const musicRuns = useMemo(() => visible.filter(isMusicRun), [visible]);
  // the recent pictures a look may be shown with and described from (DESIGN.md §53.3), and whether describing can work here
  const lookPictures = useMemo<LookPicture[]>(() => imageRuns.filter((run) => run.status === "done" && run.images[0]?.thumb_url).slice(0, 30)
    .map((run) => ({ id: run.images[0].id, thumb_url: run.images[0].thumb_url as string, label: cut(run.prompt) })), [imageRuns]);
  const vectorRuns = useMemo(() => visible.filter(isVectorRun), [visible]);
  const speechRuns = useMemo(() => visible.filter(isSpeechRun).filter((run) => !run.hidden), [visible]); // readings (a sample or a design is never in a list, DESIGN.md §38.4)
  const videoRuns = useMemo(() => visible.filter(isVideoRun), [visible]); // clips (DESIGN.md §46)
  const videoChoices = useMemo(() => pictureChoices(imageRuns), [imageRuns]); // the pictures of the history a clip can start from
  // The reading in the player is looked for among all the runs the page has, not only those the filter shows, so that choosing another filter does not stop it. If it is
  // gone (deleted for good) the player goes with it. Closing returns focus to the card it was opened from.
  const listeningRun = listening ? state.runs[listening.id] : undefined;
  useEffect(() => {
    if (listening && !listeningRun) setListening(null);
  }, [listening, listeningRun]);
  const closeReader = () => {
    const id = listening?.id;
    setListening(null);
    if (id) window.setTimeout(() => cardReuseButton(id)?.focus(), 0);
  };
  const reader = listening && listeningRun && isSpeechRun(listeningRun) ? { run: listeningRun, turn: listening.turn, pieces: speechPieces, onClose: closeReader } : undefined;
  const tabRuns = tab === "music" ? musicRuns : tab === "vector" ? vectorRuns : tab === "speech" ? speechRuns : tab === "video" ? videoRuns : imageRuns;
  // the name the server counts this filter under (null: it has no count)
  const countName = filter.deleted === true && filter.kept === null ? "deleted" : filter.deleted === false ? (filter.kept === true ? "kept" : filter.kept === null ? "all" : null) : null;
  // The counts are asked for within the project that is chosen (DESIGN.md §32.5), so they are only used for the filter they describe: a number
  // that arrived for another project must never decide that this one is empty
  const scopedCounts = state.countsScope === countsScope(filter) ? state.counts : null;
  const knownEmpty = !!scopedCounts && countName !== null && scopedCounts[tabKind][countName] === 0; // the server says this tab has none
  // The project folders (DESIGN.md §32), and which kind of filter is on: it decides what a card shown only while it works says (§29.3, §32.1)
  const projects = state.projects ?? NO_PROJECTS;
  const projectNameMax = caps?.limits.project_name_max ?? 60;
  const speechEngines = caps?.speech.engines;
  const engineTitles = useMemo(() => engineTitlesOf(speechEngines), [speechEngines]); // for the places that say which model is loading (DESIGN.md §39.7)
  const viewScope: ViewScope = hasSearchOrFilters(filter) ? "filters" : filter.project !== null ? "project" : "kept";
  const nameOfProject = (id: string | null): string | null => (id === null ? null : projects.find((project) => project.id === id)?.name ?? null);
  const lookingForMore = runsReady && tabRuns.length === 0 && more && !knownEmpty && !loadOlderFailed; // none on this tab yet: the next page may have some
  const waitingList = status?.queue.enlarge_waiting;
  const enlargeWaiting = useMemo<ReadonlySet<string>>(() => new Set(waitingList ?? []), [waitingList]); // Enlarge requests queued behind a picture (§28.3)

  // The tab says which build the server is running, too.
  useEffect(() => {
    document.title = version ? `AI Studio v${version}` : "AI Studio";
  }, [version]);

  const start = useCallback(async () => {
    setStartupError(null);
    try {
      const nextCaps = await api.capabilities();
      dispatch({ type: "caps", caps: nextCaps });
      const loaded = loadOptions(nextCaps, store);
      // 1.16 made 16:9 the default shape: the first time this browser opens the page, a saved 1:1 is moved to it, with a note (DESIGN.md §34.2)
      const { options: current, moved } = moveSavedSquare(loaded.options, store);
      setOptions(current);
      if (loaded.repaired) push("info", "Some saved options were out of date and have been reset.");
      if (moved) push("info", MOVED_NOTE);
      if (!store.available) push("info", "This browser is blocking storage, so your options won't be remembered.");
    } catch (error) {
      setStartupError(error instanceof Error ? error.message : String(error));
    }
  }, [store, push]);

  useEffect(() => {
    void start();
  }, [start]);

  // What the server can do changed (the start-up checks finished, or the video licence was acknowledged or withdrawn): read it again
  const refreshCaps = useCallback(() => void api.capabilities().then((c) => dispatch({ type: "caps", caps: c })).catch(() => undefined), []);

  useEventStream(dispatch, {
    onCapabilitiesChanged: () => refreshCaps(),
    onBuilderChanged: () => setBuilderTick((n) => n + 1),
    onSpeechJob: speechJobs.emit,
    onReadingPiece: speechPieces.emit,
  });

  useEffect(() => {
    if (options) saveOptions(options, store);
  }, [options, store]);
  // A picture dropped anywhere but the prompt card would make the browser open it and leave the page.
  useEffect(() => {
    const stop = (e: DragEvent) => {
      if (e.dataTransfer?.types.includes("Files")) e.preventDefault();
    };
    window.addEventListener("dragover", stop);
    window.addEventListener("drop", stop);
    return () => {
      window.removeEventListener("dragover", stop);
      window.removeEventListener("drop", stop);
    };
  }, []);
  useEffect(() => {
    store.set(PROMPT_KEY, prompt);
  }, [prompt, store]);

  const send = useCallback(async (build: (prompt: string, options: Options, caps: NonNullable<typeof state.caps>) => CreateRunBody) => {
    if (!caps || !options || !prompt.trim() || submitting) return null;
    const problem = optionsProblem(options, caps);
    if (problem) {
      setFormProblem(`Check the options: ${problem}`);
      setOptionsOpen(true);
      return null;
    }
    setSubmitting(true);
    setFormProblem(null);
    try {
      const body = build(prompt, options, caps);
      const ref = refOf(fromPrompt);
      const run = await api.createRun(ref ? { ...body, prompt_ref: ref } : body);
      dispatch({ type: "runUpsert", run });
      return run;
    } catch (error) {
      const err = error as ApiError;
      if (err.status === 422) setFormProblem(err.message);
      else push("error", err.status === 429 ? err.message : `Couldn't start the run: ${err.message}`);
      return null;
    } finally {
      setSubmitting(false);
    }
  }, [caps, options, prompt, submitting, push, fromPrompt]);

  // Generate sends the size and scale; Edit sends the tray's images in order. Once an edit is sent the server owns
  // copies of them, so the tray now points at those and stays usable for the next try.
  const submit = async () => {
    if (!options) return;
    if (options.mode !== "edit") {
      await send(buildRequest);
      return;
    }
    if (submitBlock(tray.items, tray.cap)) return;
    const inputs = inputRefs(tray.items);
    const shapeFrom = shapeFromForRequest(tray.items, tray.shapeKey);
    const localEdit = localEditFor(tray.items, caps?.limits.local_edit); // the region marked on a picture, if one is: only that part changes (DESIGN.md §48)
    const run = await send((text, chosen, capabilities) => buildEditRequest(text, chosen, capabilities, inputs, shapeFrom, localEdit));
    if (run) tray.adoptRun(run);
  };
  const submitDraft = useCallback(() => send(draftRequest), [send]);

  // A model that was chosen and is no longer on offer (its manifest was removed, or its check failed on a Look again) is the studio's own, from this moment: the form says so and the next run is made
  // by it, instead of a form that says one model and a request that names none (DESIGN.md §52.6).
  useEffect(() => {
    if (serverCaps && options && options.imageModel && !chosenModel(serverCaps, options.imageModel)) {
      setOptions(chooseImageModel(options, "", serverCaps));
      push("info", "The image model you had chosen is not available now, so the studio's own is chosen.");
    }
  }, [serverCaps, options, push]);

  // The saved looks (DESIGN.md §53): read at the start and after every change in the dialog. A look that has gone (deleted elsewhere) is un-chosen, with a note, as a model that has gone is.
  const [looks, setLooks] = useState<Look[]>([]);
  const [looksReady, setLooksReady] = useState(false);
  const [looksOpen, setLooksOpen] = useState(false);
  const refreshLooks = useCallback(() => api.looks().then((found) => { setLooks(found); setLooksReady(true); }).catch(() => setLooksReady(true)), []);
  useEffect(() => {
    if (serverCaps?.creative) refreshLooks();
  }, [serverCaps?.creative, refreshLooks]);
  useEffect(() => {
    if (looksReady && options && options.lookId && !lookById(looks, options.lookId)) {
      setOptions({ ...options, lookId: "" });
      push("info", "The look you had chosen is not there any more, so no look is chosen.");
    }
  }, [looksReady, looks, options, push]);

  // The Director tab (DESIGN.md §54, §56): its sessions are the server's, and the page looks at them while the tab is open or any is working
  const creativeSessions = useCreativeSessions(tab === "director", !!serverCaps?.creative);
  const [lookingAgain, setLookingAgain] = useState(false);
  /** Look again (DESIGN.md §52.8): the server reads the manifests and checks each model again; the page takes what it answers as the new capabilities. */
  const lookAgain = async () => {
    setLookingAgain(true);
    try {
      await api.recheckImageModels();
      const fresh = await api.capabilities();
      dispatch({ type: "caps", caps: fresh });
      const models = modelsOf(fresh);
      push("info", `${models.length} image model${models.length === 1 ? "" : "s"} on offer.`);
    } catch (error) {
      push("error", `Couldn't look again: ${(error as ApiError).message}`);
    } finally {
      setLookingAgain(false);
    }
  };

  // Try every model (DESIGN.md §52.6): the same words and the same seed on every model that can run here, each at its own usual steps and at the shape chosen (its own default shape when the
  // shape is a custom size), so that the pictures differ by the model and by nothing else the person can control. They are separate runs in the history; two of the pictures can be put side by side
  // with Compare in the viewer.
  const [tryingAll, setTryingAll] = useState(false);
  const submitEveryModel = async () => {
    if (!serverCaps || !options || !prompt.trim() || tryingAll || submitting) return;
    const models = comparisonModels(serverCaps).filter((model) => model.default || chosenModel(serverCaps, model.id));
    const seed = options.seedLocked ? options.seed : randomSeed(serverCaps.limits.seed.max - serverCaps.limits.num_images.max);
    setTryingAll(true);
    setFormProblem(null);
    let sent = 0;
    try {
      for (const model of models) {
        const forModel = capsForModel(serverCaps, model.default ? "" : model.id);
        const mine = { ...chooseImageModel(options, model.default ? "" : model.id, serverCaps), mode: "generate" as const, seedLocked: true, seed, numImages: 1 };
        if (options.aspect !== "custom" && model.aspect_ratios[options.aspect]) mine.aspect = options.aspect;
        const body = buildRequest(prompt, mine, forModel);
        const ref = refOf(fromPrompt);
        dispatch({ type: "runUpsert", run: await api.createRun(ref ? { ...body, prompt_ref: ref } : body) });
        sent += 1;
      }
      push("info", `Sent ${sent} runs, one per model, all with seed ${seed}. Open two of the pictures in the viewer and press Compare to see them side by side.`);
    } catch (error) {
      const err = error as ApiError;
      if (err.status === 422) setFormProblem(err.message);
      else push("error", `Couldn't start all the runs${sent ? ` (${sent} were sent)` : ""}: ${err.message}`);
    } finally {
      setTryingAll(false);
    }
  };

  // Load or unload the model from the header. The new state arrives over the event stream like every other change, so
  // the answer is not used to move the pill: it could overtake a later event and make the pill go backwards.
  const changeModel = useCallback(async ({ kind, model, engine }: ModelAction) => {
    setModelBusy(true);
    try {
      // the speech model is one engine: Load names it (DESIGN.md §38.3); Unload stops whichever speech engine is loaded
      if (model === "speech") await (kind === "load" ? speechApi.loadEngine(engine ?? "") : speechApi.unloadEngine());
      else await (kind === "load" ? api.loadModel(model) : api.unloadModel(model));
      return true;
    } catch (error) {
      push("error", `Couldn't ${kind} the ${model === "music" ? "music model" : model === "speech" ? "speech model" : "model"}: ${(error as ApiError).message}`);
      return false;
    } finally {
      setModelBusy(false);
    }
  }, [push]);

  // A "check the options" message is stale as soon as the options change.
  const changeOptions = (next: Options) => {
    setOptions(next);
    setFormProblem(null);
  };

  // Continue after a Cancel, Retry after a failure: both make the rest of a reading, from the first piece not made (DESIGN.md §38.6)
  const continueReading = async (run: Run) => {
    try {
      dispatch({ type: "runUpsert", run: await speechApi.continueReading(run.id) });
    } catch (error) {
      push("error", `Couldn't continue the reading: ${(error as ApiError).message}`);
    }
  };

  const changeTab = (next: TabId) => {
    setTab(next);
    saveTab(next, store);
  };

  // Generate now, Quick try and Use in … from the Prompt builder (DESIGN.md §37.2): they fill the Images form (with an Undo), the Vector and Music forms, or queue a run at once
  const promptUse = usePromptUse({
    from: fromPrompt, setFrom: setFromPrompt, caps, options, setOptions, prompt, setPrompt, clearProblem: () => setFormProblem(null), tray, store, push, showTab: changeTab,
    upsert: (run) => dispatch({ type: "runUpsert", run }), focusPrompt: () => promptRef.current?.focus({ preventScroll: true }),
  });

  // a prompt's versions show the pictures made from them: read the prompt again when a run made from one appears or finishes (a quick try shows its thumbnail on the version)
  const madeFromPrompts = useMemo(() => Object.values(state.runs).filter((run) => run.prompt_ref !== null).map((run) => `${run.id}:${run.status}`).sort().join(","), [state.runs]);
  const sawPromptRuns = useRef(madeFromPrompts);
  useEffect(() => {
    if (sawPromptRuns.current === madeFromPrompts) return;
    sawPromptRuns.current = madeFromPrompts;
    setBuilderTick((n) => n + 1);
  }, [madeFromPrompts]);

  // asking the Prompt builder for something: it is told once (a new seq), and the tab is shown
  const askBuilder = (command: (seq: number) => BuilderCommand) => {
    setBuilderCommand((current) => command((current?.seq ?? 0) + 1));
    changeTab("builder");
  };
  const builderSetUp = !!caps?.builder.configured;
  const promptLinks = useMemo<PromptLinks>(() => ({
    open: (promptId) => askBuilder((seq) => ({ seq, kind: "open-prompt", id: promptId })),
    refine: builderSetUp ? (run, image) => {
      const ref = run.prompt_ref && !run.prompt_ref.deleted && run.prompt_ref.title !== null ? run.prompt_ref : null;
      setLightbox(null);
      askBuilder((seq) => ({ seq, kind: "refine", target: {
        runId: run.id, kind: run.mode === "edit" ? "edit" : "images", text: run.prompt, negative: run.options.negative_prompt ?? null, imageId: image?.id ?? null,
        prompt: ref ? { id: ref.id, project_id: run.project_id } : null,
      } }));
    } : null,
    // (only whether the builder is set up changes what these do; everything else they use is stable)
  }), [builderSetUp]);
  // the pictures that can be attached to a chat from the history: results of finished runs, newest first
  const historyPictures = useMemo<HistoryPicture[]>(() => {
    const pictures: HistoryPicture[] = [];
    for (const run of imageRuns) {
      if (run.deleted_at !== null) continue;
      run.images.forEach((image, i) => {
        if (image.thumb_url && pictures.length < 60) pictures.push({ id: image.id, thumbUrl: image.thumb_url, label: `${run.prompt.slice(0, 80)}${run.images.length > 1 ? `, picture ${i + 1}` : ""}` });
      });
    }
    return pictures;
  }, [imageRuns]);
  // Help me write this (Edit): the builder opens with the tray's pictures, in the tray's order
  const trayPictures = tray.items.flatMap((item) => (item.state === "ready" && item.ref ? ["upload_id" in item.ref ? item.ref.upload_id : item.ref.image_id] : []));
  const helpWriteProblem = !builderSetUp ? "The Prompt builder is not set up (see its tab)." : trayPictures.length === 0 ? "Add the pictures to edit first: the builder is given them, in order." : null;

  const reuse = (run: ImageRun) => {
    if (!caps || !options) return;
    // a run made from a saved prompt brings its chip back, if the prompt is still there; any other run takes the chip away (rule 3)
    const ref = run.prompt_ref;
    setFromPrompt(ref && !ref.deleted && ref.title !== null ? { promptId: ref.id, version: ref.version, title: ref.title } : null);
    setPrompt(run.prompt);
    setOptions(optionsFromRun(run, caps, options));
    setFormProblem(null);
    let message = run.options.draft
      ? "Loaded the prompt. Your size, steps and seed are unchanged, so Generate makes the full-size image."
      : `Loaded the prompt and options. Seed locked to ${run.options.seed}.`;
    if (run.mode === "edit" && caps.modes.includes("edit")) {
      // An edit comes back with its images, in order, copied into a fresh tray (they stay with the original run too).
      // a local edit's mask is not a picture to edit: it goes back onto the picture it was marked on (DESIGN.md §48.6)
      const all = viewerItems(run).flatMap((item) => (item.kind === "source" ? [item] : []));
      const pictureItems = all.filter((item) => item.input.role !== "mask");
      const sources = pictureItems.map((item) => viewerKnown(run, item));
      const maskInput = all.find((item) => item.input.role === "mask")?.input;
      const local = run.options.local_edit;
      const index = local ? pictureItems.findIndex((item) => item.input.position === local.base) : -1; // the picture the region was marked on: by the place it had among all the images
      const region = local && maskInput && index >= 0 ? { index, input: maskInput, edge: edgeOfRun(local, sources[index], caps.limits.local_edit) } : undefined;
      const outcome = tray.replaceWith(sources, region);
      tray.setShapeKey(run.options.shape_from ? outcome.keys[run.options.shape_from - 1] ?? null : null);
      message = `Loaded the prompt, options and ${outcome.added} ${outcome.added === 1 ? "image" : "images"}. Seed locked to ${run.options.seed}.`
        + (outcome.skipped ? ` ${outcome.skipped} did not fit: one edit takes at most ${tray.cap}.` : "");
    }
    push("info", message);
    window.scrollTo({ top: 0, behavior: prefersReducedMotion() ? "auto" : "smooth" });
    promptRef.current?.focus({ preventScroll: true });
  };

  // From a card the answer is a toast; from the viewer (`image` given: that one image, DESIGN.md §24) it is a note
  // inside the viewer, because the page behind a modal, toasts included, is hidden from screen readers.
  const regenerateLarger = (run: ImageRun, image?: ImageInfo) =>
    once(`larger:${run.id}:${image?.id ?? "run"}`, async () => {
      const body = largerRequest(run, image);
      if (!body) return;
      const tell = (kind: "info" | "error", text: string) =>
        image && lightboxOpen.current ? setLightbox((current) => (current ? { ...current, notice: { kind, text } } : current)) : push(kind, text);
      try {
        dispatch({ type: "runUpsert", run: await api.createRun(body) });
        tell("info", `Queued ${image ? "this image " : ""}at ${body.options.width}×${body.options.height}. A bigger size is a new picture, so expect it to differ from this one.`);
      } catch (error) {
        const err = error as ApiError;
        tell("error", err.status === 429 ? err.message : `Couldn't regenerate: ${err.message}`);
      }
    });

  // More like this (DESIGN.md §43.3). The button opens the dialog for a run (from a card) or for a picture of it (from the viewer); Make builds an ordinary run from the answer and queues it. A
  // refusal is shown inside the dialog in the server's words and the dialog stays open, as the viewer's answers stay in the viewer. On success the dialog and the viewer close, since the new
  // run's card is on the page, with a note saying so.
  const openMoreLikeThis = (run: ImageRun, image: ImageInfo | null) => {
    setMoreError(null);
    setMoreTarget({ run, image });
  };
  const makeMoreLikeThis = async (ask: MoreLikeThisAsk) => {
    if (!moreTarget || moreMaking) return;
    setMoreMaking(true);
    setMoreError(null);
    try {
      dispatch({ type: "runUpsert", run: await api.createRun(variationRequest(moreTarget.run, ask)) });
      setMoreTarget(null);
      setLightbox(null);
      push("info", `Queued ${ask.count} ${ask.count === 1 ? "picture" : "pictures"} more like this.`);
    } catch (error) {
      const err = error as ApiError;
      setMoreError(err.status === 429 ? err.message : `Couldn't make them: ${err.message}`);
    } finally {
      setMoreMaking(false);
    }
  };

  // The compare basket (§43.5). Add to compare is a toggle. A third picture is refused in words and the viewer offers to put it in place of the first (`replaceOffered`).
  const tellInViewer = (text: string | undefined) =>
    setLightbox((current) => (current ? { ...current, notice: text ? { kind: "info", text } : undefined } : current));
  const toggleCompare = (picture: { id: string }) => {
    if (!lightbox) return;
    const answer = basketToggle(basket, { runId: lightbox.runId, imageId: picture.id });
    setBasket(answer.basket);
    setReplaceOffered(answer.full);
    tellInViewer(answer.full ? "The compare basket holds two pictures. Press Replace the first to put this one in." : undefined);
  };
  const replaceCompare = (picture: { id: string }) => {
    if (!lightbox) return;
    setBasket(basketReplaceFirst(basket, { runId: lightbox.runId, imageId: picture.id }));
    setReplaceOffered(false);
    tellInViewer("Put in the compare basket, in place of the first picture.");
  };

  // Make the 4K copy of one result image (DESIGN.md §27). The answer is the run, with the image's `four_k` filled in. As for
  // Regenerate larger, the answer is a toast on a card and a note inside the viewer when it is open when the answer comes.
  const tellAboutImage = (kind: "info" | "error", text: string) =>
    lightboxOpen.current ? setLightbox((current) => (current ? { ...current, notice: { kind, text } } : current)) : push(kind, text);

  const make4k = (image: FourKTarget) =>
    once(`4k:${image.id}`, async () => {
      const tell = tellAboutImage;
      setMaking4k((current) => new Set(current).add(image.id));
      try {
        const run = await api.makeFourK(image.id);
        dispatch({ type: "runUpsert", run });
        tell("info", fourKMadeText([...run.images, ...run.inputs].find((candidate) => candidate.id === image.id) ?? image));
      } catch (error) {
        const err = error as ApiError;
        tell("error", fourKFailedText(err.status, err.message));
      } finally {
        setMaking4k((current) => {
          const next = new Set(current);
          next.delete(image.id);
          return next;
        });
      }
    });

  // Enlarge one image to the 4K frame with the upscaler model (DESIGN.md §28). It can take a minute or more, so the button says so
  // meanwhile; the answer is the run, with the image's `four_k` filled in (method `model`), told as Make 4K's is.
  const enlargeImage = (image: FourKTarget) =>
    once(`enlarge:${image.id}`, async () => {
      setEnlarging((current) => new Set(current).add(image.id));
      try {
        const run = await api.enlargeImage(image.id);
        dispatch({ type: "runUpsert", run });
        tellAboutImage("info", enlargedText([...run.images, ...run.inputs].find((candidate) => candidate.id === image.id) ?? image));
      } catch (error) {
        const err = error as ApiError;
        tellAboutImage("error", enlargeFailedText(err.status, err.message, err.hint));
      } finally {
        setEnlarging((current) => {
          const next = new Set(current);
          next.delete(image.id);
          return next;
        });
      }
    });

  // A picture from this computer: sent, made 4K and saved as a download. Nothing is added to the history (DESIGN.md §27.9).
  const upscalePicture = (file: File) =>
    once("upscale-picture", async () => {
      setUpscaling(true);
      try {
        const picture = await api.upscalePicture(file);
        saveBlob(picture.blob, picture.filename);
        push("success", upscaledText(file.name, picture));
      } catch (error) {
        push("error", upscaleFailedText(file.name, (error as ApiError).message));
      } finally {
        setUpscaling(false);
      }
    });

  /** Edit this: add a picture the server already has to the tray, and switch to Edit. From the viewer a refusal is
   *  shown inside it (§24.2). Returns whether the picture was added. */
  const editThis = (image: KnownImage, fromViewer: boolean): boolean => {
    if (!caps?.modes.includes("edit") || !options) return false;
    if (tray.room === 0) {
      const text = `One edit takes at most ${tray.cap} images. Remove one from the tray first.`;
      if (fromViewer) setLightbox((current) => (current ? { ...current, notice: { kind: "error", text } } : current));
      else push("error", text);
      return false;
    }
    const n = tray.items.length + 1;
    tray.addKnown([image]);
    setOptions({ ...options, mode: "edit" });
    setFormProblem(null);
    setLightbox(null);
    push("info", `Added as image ${n}. Describe the change, or add more pictures.`);
    window.scrollTo({ top: 0, behavior: prefersReducedMotion() ? "auto" : "smooth" });
    promptRef.current?.focus({ preventScroll: true });
    return true;
  };

  /** Put "image N" in the prompt at the caret (at the end if the prompt has never been focused). */
  const insertImageRef = (position: number) => {
    const box = promptRef.current;
    const from = caretKnown.current && box ? box.selectionStart : prompt.length;
    const to = caretKnown.current && box ? box.selectionEnd : prompt.length;
    const result = insertReference(prompt, from, to, position, caps?.limits.prompt_chars);
    if (!result) {
      push("error", "The prompt is too long to add that.");
      return;
    }
    setPrompt(result.text);
    setFormProblem(null);
    requestAnimationFrame(() => {
      box?.focus({ preventScroll: true });
      box?.setSelectionRange(result.caret, result.caret);
    });
  };

  /** Pictures dropped on the prompt card or pasted anywhere on the Images tab (DESIGN.md §36). In Edit they go to the tray; in Generate they are added and the
   *  card becomes Edit, keeping the prompt, with a toast that offers Undo. The rules are in `takePictures`. */
  const handleFiles = (files: File[]) => {
    if (!caps || !options) return;
    takePictures(files, {
      canEdit: caps.modes.includes("edit"), mode: options.mode === "edit" ? "edit" : "generate", trayCount: () => tray.items.length,
      addFiles: tray.addFiles, note: tray.note, remove: tray.remove, push,
      // the newest options, so that Undo, which runs later, does not put back what was there when the paste happened
      setMode: (mode) => {
        setOptions((current) => (current ? { ...current, mode } : current));
        if (mode === "edit") setFormProblem(null);
      },
    });
  };

  /** Pictures for Upscale a picture… (chosen, dropped on it, or pasted while it has the focus): the first is used, and the person is told when there were more,
   *  or when it is still busy with the last one (§36.2). */
  const upscaleFiles = (files: File[]) => {
    if (files.length === 0) return;
    if (upscaling || inFlight.current.has("upscale-picture")) {
      push("info", STILL_UPSCALING);
      return;
    }
    if (files.length > 1) push("info", `Upscaling the first picture only; the other ${files.length - 1} ${files.length === 2 ? "was" : "were"} left out.`);
    void upscalePicture(files[0]);
  };

  // One listener for pasted pictures on the whole page (§36.4): the prompt box, the bare page, a button, Upscale a picture… when it has the focus
  usePicturePaste({
    tab, ready: !!caps && !!options, onTray: handleFiles, onUpscale: upscaleFiles, onBuilder: (files) => builderAttach.current?.(files), onVideo: (files) => videoPaste.current?.(files),
    onWrongTab: () => push("info", PICTURES_ON_IMAGES_TAB),
  });

  /** Animate this: a picture becomes the first frame of a clip, and the Video tab opens with it (DESIGN.md §46.11). It is refused in words when the Video tab cannot make clips here, when
   *  the picture's run is still being made, or when it is in the bin. From the viewer a refusal is shown inside it. Returns whether the Video tab took it. */
  const animateThis = (image: KnownImage, run: ImageRun, fromViewer: boolean): boolean => {
    const refuse = (text: string): boolean => {
      if (fromViewer) setLightbox((current) => (current ? { ...current, notice: { kind: "error", text } } : current));
      else push("error", text);
      return false;
    };
    if (!caps?.video.available) return refuse("The Video tab can't make clips on this machine. Open it to see why.");
    if (run.status !== "done") return refuse("This picture is still being made. Animate it when it is done.");
    if (run.deleted_at !== null) return refuse("This run is in the bin. Restore it first.");
    setAnimate((current) => ({
      seq: (current?.seq ?? 0) + 1, prompt: run.prompt,
      picture: { ref: { image_id: image.imageId }, thumbUrl: image.thumbUrl, width: image.width, height: image.height, label: image.name, hasAlpha: image.hasAlpha },
    }));
    setLightbox(null);
    changeTab("video");
    window.scrollTo({ top: 0, behavior: prefersReducedMotion() ? "auto" : "smooth" });
    requestAnimationFrame(() => document.querySelector<HTMLTextAreaElement>("[data-video-form] textarea")?.focus({ preventScroll: true }));
    return true;
  };

  const applyStarter = () => {
    if (!options || prompt.trim()) return;
    setPrompt("Extract the main subject of image 1.");
    changeOptions({ ...options, transparent: true });
    push("info", "Prompt filled in, and Transparent is on.");
  };

  const retry = async (run: ImageRun) => {
    try {
      dispatch({ type: "runUpsert", run: await api.createRun(retryRequest(run)) });
    } catch (error) {
      push("error", `Couldn't retry: ${(error as Error).message}`);
    }
  };

  const copy = async (run: Run) => {
    const what = isMusicRun(run) ? "description" : "prompt";
    const ok = await copyText(run.prompt);
    push(ok ? "success" : "error", ok ? `${what[0].toUpperCase()}${what.slice(1)} copied.` : `Couldn't copy. Select the ${what} text instead.`);
  };

  /** Run `task` unless the same one is already under way for this run (a double click, or Enter held down). */
  const once = async (key: string, task: () => Promise<void>) => {
    if (inFlight.current.has(key)) return;
    inFlight.current.add(key);
    try {
      await task();
    } finally {
      inFlight.current.delete(key);
    }
  };

  // A queued run is taken out of the queue at once; a running one asks first, because it stops the work.
  const requestCancel = (run: Run) => {
    if (run.status === "running") {
      setPendingCancel(run);
      return;
    }
    // The Cancel button is about to disappear; keep a keyboard user's place on the same card.
    cardReuseButton(run.id)?.focus({ preventScroll: true });
    void cancel(run);
  };

  const cancel = (run: Run) =>
    once(`cancel:${run.id}`, async () => {
      try {
        dispatch({ type: "runUpsert", run: await api.cancelRun(run.id) });
      } catch (error) {
        const err = error as ApiError;
        if (err.status === 409) push("info", "That run had already finished.");
        else if (err.status === 404) push("info", "That run no longer exists.");
        else push("error", `Couldn't cancel: ${err.message}`);
      }
    });

  const confirmCancel = () => {
    const run = pendingCancel;
    setPendingCancel(null);
    if (run) void cancel(run);
  };

  // Keep or stop keeping. In the Kept view, stopping takes the card out of the list, so a toast says so, says when the run will be
  // deleted, and offers Undo (DESIGN.md §29.4); and keyboard focus, which was on the card, moves to the filter bar.
  const toggleKeep = (run: Run) =>
    once(`keep:${run.id}`, async () => {
      // (A run in a project stays kept, DESIGN.md §32.3, and its card's Keep button is locked, so this is not reached for one. A stale card, one
      // that does not know yet that the run was filed on another page, gets the server's refusal instead: see the catch below.)
      // Stopping to keep a run takes its card out of the Kept view. A run that is still working stays: it is shown while it works.
      const leaves = run.pinned && filter.kept === true && !working(run);
      try {
        const updated = await api.keepRun(run.id, !run.pinned);
        dispatch({ type: "runUpsert", run: updated });
        if (leaves && !updated.pinned) {
          refocus.current = true; // see the effect below: once the list has been drawn without the card
          push("info", unkeptText(updated), { label: "Undo", run: () => void keepAgain(updated) });
        }
      } catch (error) {
        const err = error as ApiError;
        // filed in a project on another page meanwhile: it stays kept, and the server says how to change that
        if (err.code === "run_in_project") push("info", err.message);
        else push("error", err.status === 404 ? "That run no longer exists." : `Couldn't ${run.pinned ? "stop keeping" : "keep"} it: ${err.message}`);
      }
    });

  // The Undo on the "No longer kept" toast: keep the run again. It comes back into the view by itself, since the cache still holds it.
  const keepAgain = (run: Run) =>
    once(`keep:${run.id}`, async () => {
      try {
        dispatch({ type: "runUpsert", run: await api.keepRun(run.id, true) });
      } catch (error) {
        const err = error as ApiError;
        push(err.status === 404 ? "info" : "error", err.status === 404 ? "That run no longer exists, so it cannot be kept again." : `Couldn't keep it again: ${err.message}`);
      }
    });

  // Delete (DESIGN.md §30): a finished run goes to the bin, with a toast and Undo; a run in the bin, a run that is only waiting, and any run when
  // there is no bin are deleted for good.
  const binDays = caps?.limits.bin_days ?? 0;

  const confirmDelete = async () => {
    const run = pendingDelete;
    setPendingDelete(null);
    if (!run) return;
    try {
      // a finished run goes to the bin: the page keeps the run (it now has `deleted_at`, which takes it out of the list) and the toast offers
      // Undo. Anything else is deleted for good, and the page drops it.
      if (canBin(run, binDays)) {
        const updated = await api.binRun(run.id);
        dispatch({ type: "runUpsert", run: updated });
        push("info", binnedText(run, binDays), { label: "Undo", run: () => void restore(updated, false) });
      } else {
        await api.deleteRun(run.id);
        dispatch({ type: "runDeleted", id: run.id });
      }
    } catch (error) {
      push("error", `Couldn't delete: ${(error as Error).message}`);
    }
  };

  // Restore a run from the bin: it goes back as it was, with a fresh clock if it is not kept (§30.4). Pressed on a card in the bin, the card
  // leaves the list, so keyboard focus is looked after as for Keep (§29.4); from the Undo toast there is nothing to look after.
  const restore = (run: Run, fromCard: boolean) =>
    once(`restore:${run.id}`, async () => {
      try {
        const updated = await api.restoreRun(run.id);
        if (fromCard) refocus.current = true;
        dispatch({ type: "runUpsert", run: updated });
        push("info", restoredText(updated, Date.now(), nameOfProject(updated.project_id)));
      } catch (error) {
        const err = error as ApiError;
        // 404: someone deleted it for good meanwhile. 409: it is not in the bin any more (restored elsewhere). Both are said quietly, since
        // nothing is wrong; anything else is an error.
        push(err.status === 404 || err.status === 409 ? "info" : "error",
          err.status === 404 ? "That run no longer exists." : err.status === 409 ? "That run is not in the bin any more." : `Couldn't restore it: ${err.message}`);
      }
    });

  // ------------------------------------------------------------------ one picture or track in the bin (DESIGN.md §33)
  // Delete picture (in the viewer) and Delete track (on a track's row) ask first, then send ONE picture or track to the bin, or the whole run when it is the
  // run's last. A toast offers Undo, which is Restore. In the Deleted view a picture in the bin has Restore and Delete forever (which asks).
  const askDeleteItem = (run: Run, kind: ItemRef["kind"], item: { id: string; seed: number }, position: number, of: number) =>
    setPendingItem({ run, item: { kind, id: item.id, seed: item.seed, position, of }, last: of <= 1, forever: false });
  // what kind of item a run's deleted ones are: a Vector run's are versions, a music run's tracks, an image run's pictures
  const itemKindOf = (run: Run): ItemRef["kind"] => (run.mode === "music" ? "track" : run.mode === "vector" ? "vector" : "image");
  const askDeleteItemForever = (run: Run, item: BinnedImage | BinnedTrack | BinnedVectorItem) =>
    setPendingItem({ run, item: { kind: itemKindOf(run), id: item.id, seed: item.seed, position: null, of: 0 }, last: false, forever: true });

  // After a version left a Vector run, its viewer moves on in the same way: the next version takes its place in the list, so the same index shows it; at the end the
  // index steps back to the last one. A run that left the history, or has no version left in it, closes the viewer (DESIGN.md §35.2).
  const settleVectorViewer = (updated: Run | null) =>
    setVectorView((current) => {
      if (!current || current.binned || (updated !== null && current.runId !== updated.id)) return current;
      const count = updated !== null && isVectorRun(updated) && updated.deleted_at === null ? updated.vectors.length : 0;
      return count === 0 ? null : { ...current, index: Math.min(current.index, count - 1), notice: undefined };
    });

  // After a picture left a run, the viewer on that run moves on: the next picture takes its place in the list, so the same index shows it; at the end the
  // index steps back to the last one. A run with nothing left to show closes the viewer (DESIGN.md §33.1).
  const settleViewer = (updated: Run | null) =>
    setLightbox((current) => {
      if (!current || current.binned || (updated !== null && current.runId !== updated.id)) return current;
      const count = updated !== null && isImageRun(updated) ? viewerItems(updated).length : 0;
      return count === 0 ? null : { ...current, index: Math.min(current.index, count - 1), notice: undefined };
    });

  // what the person was told and what the request said can differ by the time it is answered: 404 (gone), 409 (the server says why in its words)
  const itemProblem = (err: ApiError, what: string, kind: ItemRef["kind"] = "image"): { kind: "info" | "error"; text: string } =>
    err.status === 404 ? { kind: "info", text: `That ${kind === "vector" ? "version" : "picture"} no longer exists.` }
      : err.status === 409 ? { kind: "info", text: err.message }
      : { kind: "error", text: `Couldn't ${what}: ${err.message}` };

  const confirmDeleteItem = async () => {
    const ask = pendingItem;
    setPendingItem(null);
    if (!ask) return;
    const { run, item, forever } = ask;
    try {
      if (!forever && binDays > 0) {
        const answer = await ITEM_API[item.kind].bin(item.id);
        dispatch({ type: "runUpsert", run: answer.run });
        if (answer.moved === "run") {
          // it was the run's last: the run is in the bin, there is nothing left to look at, and Undo restores the run
          setLightbox((current) => (current?.runId === run.id ? null : current));
          setVectorView((current) => (current?.runId === run.id ? null : current));
          push("info", binnedText(run, binDays), { label: "Undo", run: () => void restore(answer.run, false) });
        } else {
          settleViewer(answer.run);
          settleVectorViewer(answer.run);
          push("info", itemBinnedText(run, item, binDays), { label: "Undo", run: () => void restoreItem(item, false) });
        }
      } else {
        // with no bin, or from the bin: for good. The answer is nothing, so the run is read again to learn whether it went with its last picture
        await ITEM_API[item.kind].remove(item.id);
        try {
          const updated = await api.getRun(run.id);
          dispatch({ type: "runUpsert", run: updated });
          settleViewer(updated);
          settleVectorViewer(updated);
        } catch (error) {
          if ((error as ApiError).status !== 404) throw error;
          dispatch({ type: "runDeleted", id: run.id });
          settleViewer(null);
          settleVectorViewer(null);
        }
        push("info", itemDeletedText(run, item));
      }
    } catch (error) {
      const problem = itemProblem(error as ApiError, "delete it", item.kind);
      push(problem.kind, problem.text);
    }
  };

  // Restore one picture or track: it goes back into its run at its own place. From the Deleted view the card (or the whole card of the run, when it was the
  // last) leaves the list, so keyboard focus is looked after as for Restore on a run (§29.4); from the Undo toast there is nothing to look after.
  const restoreItem = (item: ItemRef & { id: string }, fromCard: boolean) =>
    once(`restore-item:${item.id}`, async () => {
      try {
        const updated = await ITEM_API[item.kind].restore(item.id);
        if (fromCard) refocus.current = true;
        dispatch({ type: "runUpsert", run: updated });
        // a version restored while its deleted ones are being looked at: the list the viewer pages through has changed under it
        setVectorView((current) => (current?.binned && current.runId === updated.id ? (isVectorRun(updated) && updated.binned_vectors.length ? { ...current, index: Math.min(current.index, updated.binned_vectors.length - 1) } : null) : current));
        // it is back at its own place: say which place that is now
        const places: { id: string }[] = updated.mode === "music" ? updated.tracks : updated.mode === "vector" ? updated.vectors : updated.images;
        const at = places.findIndex((place) => place.id === item.id);
        push("info", itemRestoredText(updated, { ...item, position: at >= 0 ? at + 1 : null, of: places.length }));
      } catch (error) {
        const err = error as ApiError;
        const words = err.status === 409 && err.code === "run_in_bin" ? "That run is in the bin. Restore the run first." : err.status === 409 ? `That ${item.kind === "vector" ? "version" : "picture"} is not in the bin any more.` : null;
        const problem = words ? { kind: "info" as const, text: words } : itemProblem(err, "restore it", item.kind);
        push(problem.kind, problem.text);
      }
    });

  // what a card of deleted pictures hands back (DESIGN.md §33.1)
  const binnedHandlers: BinnedItemHandlers = {
    onOpen: (run, index) => (run.mode === "vector" ? setVectorView({ runId: run.id, index, binned: true }) : setLightbox({ runId: run.id, index, binned: true })),
    onRestore: (run, item) => void restoreItem({ kind: itemKindOf(run), id: item.id, seed: item.seed, position: null, of: 0 }, true),
    onDeleteForever: askDeleteItemForever,
  };

  // Copy SVG code (DESIGN.md §31.12.8, §35.2): the hook fetches the file as text and copies it. From a card the answer is a toast; from the viewer it is a
  // note inside the viewer, because the page behind a modal, toasts included, is hidden from screen readers (§24.2).
  const copyVectorSvg = useCopyVectorSvg((kind, text) =>
    vectorViewOpen.current ? setVectorView((current) => (current ? { ...current, notice: { kind: kind === "error" ? "error" : "info", text } } : current)) : push(kind, text));

  // ------------------------------------------------------------------ project folders (DESIGN.md §32)
  // What a failed project request says, in words for the place that asked: a refused name or a taken one is the server's own message, a project
  // that has gone is said quietly, and anything else is an error.
  const projectProblem = (error: unknown, what: string): string => {
    const err = error as ApiError;
    if (err.status === 404) return "That project no longer exists.";
    return err.status === 422 || err.status === 409 ? err.message : `Couldn't ${what}: ${err.message}`;
  };
  // the list as the page holds it, with one project added or replaced, in order (the server's own order comes back with the next read)
  const withProjectInList = (project: Project): Project[] =>
    [...projects.filter((other) => other.id !== project.id), project].sort((a, b) => a.name.toLowerCase().localeCompare(b.name.toLowerCase()));

  // File a run in a project, and keep it: the same call moves a run that is filed already. The toast says which, and Undo puts the run back exactly
  // as it was: out of the project and not kept if it was neither, or back in the project it came from (§32.3 item 3).
  const fileInto = (run: Run, target: Project) =>
    once(`file:${run.id}`, async () => {
      const before = { projectId: run.project_id, pinned: run.pinned };
      const from = nameOfProject(run.project_id);
      try {
        const updated = await api.fileRun(run.id, target.id);
        // the card leaves the list when the view is No project, or another project: keyboard focus is looked after as for Keep (§29.4)
        if (matches(run, filter) && !matches(updated, filter)) refocus.current = true;
        dispatch({ type: "runUpsert", run: updated });
        push("info", from !== null ? movedText(run, from, target.name) : filedText(run, target.name), { label: "Undo", run: () => void undoFiling(updated, before) });
      } catch (error) {
        const err = error as ApiError;
        push(err.status === 404 || err.status === 409 ? "info" : "error",
          err.status === 404 ? (err.message.startsWith("Run") ? "That run no longer exists." : "That project no longer exists.")
            : err.status === 409 ? "That run is in the bin. Restore it before filing it in a project." : `Couldn't file it: ${err.message}`);
      }
    });

  // The Undo of a filing, a move or a taking out: the run goes back to where it was. From no project it is taken out, and un-kept if it was not
  // kept before (keep=false); from a project it is filed back there (it stays kept either way). No keyboard focus is looked after here, as it is
  // for filing and taking out: those are done from a card that is in the view and may leave it, but an Undo comes from the toast, and puts a card
  // back where it was shown (a card that the action had taken out of the view comes back into it; one that was filed into the view was not in it
  // before, so the view it is Undone in is never one that shows it).
  const undoFiling = (run: Run, before: { projectId: string | null; pinned: boolean }) =>
    once(`file:${run.id}`, async () => {
      try {
        const back = before.projectId === null ? await api.unfileRun(run.id, before.pinned) : await api.fileRun(run.id, before.projectId);
        dispatch({ type: "runUpsert", run: back });
      } catch (error) {
        const err = error as ApiError;
        push(err.status === 404 || err.status === 409 ? "info" : "error",
          err.status === 404 ? "That run or that project no longer exists, so it cannot be put back." : err.status === 409 ? "That run is not where it was filed any more." : `Couldn't put it back: ${err.message}`);
      }
    });

  // Take a run out of its project. It stays kept; the toast says so, and Undo files it back.
  const takeOut = (run: Run) =>
    once(`file:${run.id}`, async () => {
      const from = run.project_id;
      try {
        const updated = await api.unfileRun(run.id, true);
        if (matches(run, filter) && !matches(updated, filter)) refocus.current = true;
        dispatch({ type: "runUpsert", run: updated });
        push("info", takenOutText(nameOfProject(from) ?? "its project"), from === null ? undefined : { label: "Undo", run: () => void undoFiling(updated, { projectId: from, pinned: true }) });
      } catch (error) {
        const err = error as ApiError;
        push(err.status === 404 || err.status === 409 ? "info" : "error",
          err.status === 404 ? "That run no longer exists." : err.status === 409 ? "That run is not in a project any more." : `Couldn't take it out: ${err.message}`);
      }
    });

  // Make a project and file the run in it, right from the card's drop-down. A refused name is returned for the field to show; the project made
  // is added to the list at once (the server's own list follows), so the filing can name it.
  const createAndFile = async (run: Run, name: string): Promise<string | null> => {
    let project: Project;
    try {
      project = await api.createProject(name);
    } catch (error) {
      return projectProblem(error, "make the project");
    }
    dispatch({ type: "projects", projects: withProjectInList(project) });
    await fileInto(run, project);
    return null;
  };

  // The Manage projects dialog: each answers with a message when it could not be done, or null when it was.
  const createProject = async (name: string): Promise<string | null> => {
    try {
      dispatch({ type: "projects", projects: withProjectInList(await api.createProject(name)) });
      return null;
    } catch (error) {
      return projectProblem(error, "make the project");
    }
  };
  const renameProject = async (project: Project, name: string): Promise<string | null> => {
    try {
      dispatch({ type: "projects", projects: withProjectInList(await api.renameProject(project.id, name)) });
      return null;
    } catch (error) {
      return projectProblem(error, "rename the project");
    }
  };
  const deleteProject = async (project: Project): Promise<string | null> => {
    try {
      await api.deleteProject(project.id);
      dispatch({ type: "projects", projects: projects.filter((other) => other.id !== project.id) });
      push("info", `Deleted the project “${project.name}”. Its runs are kept.`);
      return null;
    } catch (error) {
      return projectProblem(error, "delete the project");
    }
  };
  // what a card needs to offer projects (DESIGN.md §32.1)
  const projectControls: ProjectControls = {
    projects,
    nameMax: projectNameMax,
    onFile: (run, id) => {
      const target = projects.find((project) => project.id === id);
      if (target) void fileInto(run, target);
    },
    onUnfile: (run) => void takeOut(run),
    onCreate: createAndFile,
  };

  // Empty bin: everything in it, both tabs, for good. The server tells every page by `run.deleted`; this page also drops what it holds, so
  // that the list does not wait for the events.
  const confirmEmptyBin = async () => {
    setPendingEmptyBin(false);
    try {
      const { deleted, pictures } = await api.emptyBin();
      for (const run of Object.values(state.runs)) if (run.deleted_at !== null) dispatch({ type: "runDeleted", id: run.id });
      // the pictures and tracks in the bin of runs that stay: the server tells every page `run.updated` for each of those runs, so the cards follow
      push("info", emptiedText(deleted, pictures, { pictures: binTotals.image.items, tracks: binTotals.music.items, versions: binTotals.vector?.items ?? 0 }));
    } catch (error) {
      push("error", `Couldn't empty the bin: ${(error as Error).message}`);
    }
  };

  const loadOlder = async () => {
    if (!view?.nextBefore) return;
    setLoadingOlder(true);
    try {
      dispatch({ type: "runsLoaded", page: await api.listRuns(view.nextBefore, filter), append: true, filter });
    } catch (error) {
      // stop the effect that reads the next page by itself from trying again and again after an error
      setLoadOlderFailed(true);
      push("error", `Couldn't load older runs: ${(error as Error).message}`);
    } finally {
      setLoadingOlder(false);
    }
  };

  // Choosing a filter: switch to it and remember the choice. The effect below reads its first page.
  const changeFilter = (next: HistoryFilter) => {
    // the Model and the Size belong to the tab being looked at; the rest is shared by every tab
    setSharedFilter({ ...next, model: null, size: null });
    setFacetChoice((all) => ({ ...all, [tabKind]: { model: next.model, size: next.size } }));
    saveFilter(next, store);
  };

  // The stream's own first page is unfiltered, so the first page of a filtered list is read from the server: when the filter is chosen,
  // and again whenever the connection comes back, so that a run kept or un-kept meanwhile is not missed (DESIGN.md §29.5).
  const loadFirstPage = useCallback(async (which: HistoryFilter) => {
    setFilterProblem(null);
    try {
      dispatch({ type: "runsLoaded", page: await api.listRuns(null, which), append: false, filter: which });
    } catch (error) {
      setFilterProblem((error as Error).message);
    }
  }, []);
  useEffect(() => {
    if (isDefault(filter) || state.connection !== "open") return;
    void loadFirstPage(filter);
  }, [key, state.connection, loadFirstPage]);

  // The counts on the filter bar are the server's; asked for again, after a short pause, whenever a run is made, deleted, kept, un-kept or
  // filed. With a project, a search or a filter chosen the bar's numbers are theirs (DESIGN.md §32.5, §45.7), so two are read: the whole history's (which Empty bin
  // needs, since it empties the whole bin) and the narrowed one. Each is stored with the scope it describes.
  const scopeNow = countsScope(filter);
  useEffect(() => {
    if (state.connection !== "open") return;
    let stale = false; // another change, or another project, has made this answer out of date
    const timer = setTimeout(() => {
      void (async () => {
        try {
          const whole = await api.runCounts(null);
          if (stale) return;
          dispatch({ type: "totals", counts: whole });
          if (scopeNow === null) dispatch({ type: "counts", counts: whole, scope: null });
          else {
            const within = await api.runCounts(filter);
            if (!stale) dispatch({ type: "counts", counts: within, scope: scopeNow });
          }
        } catch {
          /* the numbers stay as they were; the next change asks again */
        }
      })();
    }, 250);
    return () => {
      stale = true;
      clearTimeout(timer);
    };
  }, [state.connection, state.countsStale, scopeNow]);

  // What the Model and Size drop-downs offer for the tab being looked at (DESIGN.md §45.7): read when the page connects, when the tab changes, and, after a short pause, whenever the
  // counts are asked for again (a run was made, deleted, filed, tagged...).
  useEffect(() => {
    if (state.connection !== "open" || tab === "builder") return;
    let stale = false;
    const timer = setTimeout(() => {
      void api.runFacets(tabKind).then((answer) => { if (!stale) setFacets((all) => ({ ...all, [tabKind]: answer })); }).catch(() => undefined);
    }, facets[tabKind] === null ? 0 : 250);
    return () => {
      stale = true;
      clearTimeout(timer);
    };
  }, [state.connection, state.countsStale, tabKind, tab]);

  // The project folders (DESIGN.md §32): read when the page connects (at once: the filter and the cards need the names), and again, after a
  // short pause, whenever the server says a project or what is filed in one changed.
  useEffect(() => {
    if (state.connection !== "open") return;
    let stale = false;
    const timer = setTimeout(() => {
      void api.listProjects().then((list) => { if (!stale) dispatch({ type: "projects", projects: list }); }).catch(() => undefined);
    }, state.projects === null ? 0 : 250);
    return () => {
      stale = true;
      clearTimeout(timer);
    };
  }, [state.connection, state.projectsStale]);

  // A project this browser remembers that no longer exists (another page deleted it): the filter goes back to any project, and a toast says so.
  useEffect(() => {
    if (state.projects === null || filter.project === null || filter.project === NO_PROJECT) return;
    if (state.projects.some((project) => project.id === filter.project)) return;
    changeFilter(withProject(filter, null));
    push("info", "That project no longer exists.");
  }, [state.projects, filter.project]);

  // A tab with nothing to show yet, while older runs are still to be read: read them, rather than say there is nothing (§29.1).
  useEffect(() => {
    setLoadOlderFailed(false);
  }, [key, tab]);
  useEffect(() => {
    if (lookingForMore && !loadingOlder) void loadOlder();
  }, [lookingForMore, loadingOlder, view?.nextBefore]);

  // The card that had keyboard focus has just left the Kept view: when the list has been drawn without it, focus is on the page and
  // goes to the filter bar instead (DESIGN.md §29.4). Done here, after the draw, because the card is still there until then.
  const refocus = useRef(false);
  useEffect(() => {
    if (!refocus.current) return;
    refocus.current = false;
    if (!document.activeElement || document.activeElement === document.body) focusFilterBar();
  }, [visible]);

  // Tags and notes (DESIGN.md §45): how a card and the viewer reach the server for them, given to them through a context. A run that stops matching the view because of what was written
  // leaves it with a toast and Undo, and focus goes to the filter bar, as it does when Keep takes a card out of the Kept view.
  const annotationActions = useAnnotationActions({ caps, filter, dispatch, push, refocus });

  // A run that is in a filtered view only while it works leaves it when it is done, unless it was kept; the page says so (§29.3).
  const watched = useRef<ReadonlySet<string>>(new Set());
  useEffect(() => {
    const next = watchWorking(watched.current, state.runs, filter);
    watched.current = next.watched;
    for (const run of next.left) push("info", leftTheViewText(run, viewScope), { label: "Show all", run: () => changeFilter(NO_FILTER) });
  }, [state.runs, filter]);

  if (startupError) {
    return (
      <main className="app-main startup-error">
        <h1>Can't reach the studio</h1>
        <p>{startupError}</p>
        <button type="button" className="button primary" onClick={() => void start()}>Try again</button>
      </main>
    );
  }

  const found = lightbox ? state.runs[lightbox.runId] : undefined;
  // The viewer shows the run's own pictures; on a card of deleted pictures it shows THOSE (DESIGN.md §33.1), as a run made of them, with no sources. A
  // run whose pictures were all restored meanwhile has nothing left to show.
  const lightboxRun = found && isImageRun(found) ? (lightbox?.binned ? (found.binned_images.length ? { ...found, inputs: [], images: found.binned_images } : null) : found) : null;
  // the Vector viewer shows the run's own versions; from a card of deleted versions it shows THOSE (§35.2). A run with none left to show closes it.
  const foundVideo = videoView ? state.runs[videoView] : undefined; // the clip in the viewer; one that is gone, or has no clip yet, closes it
  const videoViewRun = foundVideo && isVideoRun(foundVideo) && foundVideo.video ? foundVideo : null;
  const foundVector = vectorView ? state.runs[vectorView.runId] : undefined;
  const vectorViewRun = foundVector && isVectorRun(foundVector) && (vectorView?.binned ? foundVector.binned_vectors.length > 0 : foundVector.vectors.length > 0) ? foundVector : null;
  // The compare basket's pictures, found among the runs the page holds: one whose run or picture has gone since (deleted, or sent to the bin) is simply not there, so the count and the view
  // never show a picture that cannot be shown. Keep this one keeps the run the picture is in (§43.5), and does nothing for a run that is kept already.
  const comparePictures = basket.map((item) => resolveBasketItem(state.runs, item)).filter((picture): picture is ComparePicture => picture !== null);
  const keepFromCompare = (runId: string) => {
    const run = state.runs[runId];
    if (run && !run.pinned) void toggleKeep(run);
  };
  const familyRoot = filter.family !== null ? state.runs[filter.family] : undefined; // the run a family view is named for, for its pill, when the page holds it
  const transient = (run: Run) => showsWorking(filter) && working(run) && !matches(run, filter); // in this view only while it works (§29.3)
  // the whole bin, both tabs, whatever project is chosen: what Empty bin deletes (the counts on the bar are for the tab and the project shown)
  const bin = state.totals ? state.totals.image.deleted + state.totals.music.deleted + state.totals.vector.deleted + state.totals.speech.deleted + state.totals.video.deleted : null; // (every tab's bin: Empty bin empties all of it)
  // the same, as runs and pictures per tab, for the question Empty bin asks (DESIGN.md §33.1)
  const binTotals = state.totals ? binContents(state.totals) : EMPTY_BIN;
  // the one filter bar, shown above the list on both tabs (the Music tab is handed it)
  const filterBar = (
    <FilterBar filter={filter} keptCount={scopedCounts?.[tabKind].kept ?? null} deletedCount={scopedCounts?.[tabKind].deleted ?? null} binTotal={bin}
      projects={state.projects} tab={tabKind} onChange={changeFilter} onEmptyBin={() => setPendingEmptyBin(true)} onManageProjects={() => setManagingProjects(true)}
      familyLabel={familyRoot ? cut(familyRoot.prompt) : null} facets={facets[tabKind]} aspectNames={serverCaps?.aspect_ratios} searchMax={caps?.limits.annotations?.search_chars}
      resultCount={countName !== null && scopedCounts ? scopedCounts[tabKind][countName] : null} />
  );
  // what replaces "Loading…" when the first page of a filtered list could not be read: the reason, and a way to try again
  const problem =
    filterProblem && !isDefault(filter) ? (
      <div className="empty-state" role="alert">
        <p className="empty-title">{hasSearchOrFilters(filter) ? "Couldn't search your history" : filter.deleted === true ? "Couldn't load your deleted runs" : "Couldn't load your kept runs"}</p>
        <p>{filterProblem}</p>
        <button type="button" className="button small" onClick={() => void loadFirstPage(filter)}>Try again</button>
      </div>
    ) : null;
  // what an empty list says: that it is still looking (older pages may hold some), or the empty state for this filter
  const emptyFor = (kind: TabKind) =>
    lookingForMore ? <p className="loading" role="status">Looking through your older runs…</p> : (
      <EmptyHistory kind={kind} filter={filter} binDays={binDays} project={filter.project === null || filter.project === NO_PROJECT ? null : projects.find((project) => project.id === filter.project) ?? null}
        onShowAll={() => changeFilter(NO_FILTER)} onShowAnyProject={() => changeFilter(withProject(filter, null))} onClearSearch={() => changeFilter(withoutSearch(filter))} />
    );
  const musicAvailable = !!caps?.modes.includes("music");
  const canEdit = !!caps?.modes.includes("edit");
  const editing = options?.mode === "edit";
  const cost = caps && options ? editCost(tray.items.length, options.resolution, caps.limits.edit_warn_units) : null;

  return (
    <PromptLinksContext.Provider value={promptLinks}>
      <AnnotationsContext.Provider value={annotationActions}>
      <EngineTitlesContext.Provider value={engineTitles}>
      <ImageModelNamesContext.Provider value={modelNames}>
        <a className="skip-link" href="#prompt">Skip to the prompt</a>
        <Header status={status} now={now} busy={modelBusy} tab={tab === "music" ? "music" : tab === "speech" ? "speech" : tab === "video" ? "video" : "image"} musicAvailable={musicAvailable}
          speech={{ available: !!caps?.speech.available, engine: speechEngine }} onModel={changeModel} />
        <ConnectionBanner connection={state.connection} serverStopping={state.serverStopping} />
        <main className="app-main">
          {!caps || !options ? (
            <p className="loading" role="status">Connecting to the studio…</p>
          ) : (
            <>
              <Tabs tab={tab} onTab={changeTab} busy={{ images: imageRuns.some(working), music: musicRuns.some(working), vector: vectorRuns.some(working), builder: builderWorking, speech: speechRuns.some(working), video: videoRuns.some(working), director: creativeSessions.anyWorking }} />
              <div className="tab-panel" role="tabpanel" id={panelId("images")} aria-labelledby={tabId("images")} hidden={tab !== "images"}>
              <PromptBar
                ref={promptRef}
                caps={caps}
                options={options}
                prompt={prompt}
                submitting={submitting}
                problem={formProblem}
                tray={
                  <Tray
                    items={tray.items}
                    cap={tray.cap}
                    notes={tray.notes}
                    announcement={tray.announcement}
                    showShape={isAutoSize(options)}
                    followed={followedPosition(tray.items, tray.shapeKey)}
                    heavy={cost?.heavy ? `This edit is heavy (${cost.label}): expect a long run, or running out of memory. Use 1K or fewer images.` : null}
                    onAdd={(files) => void tray.addFiles(files)}
                    onRemove={tray.remove}
                    onMoveBy={tray.moveBy}
                    onMoveTo={tray.moveTo}
                    onInsert={insertImageRef}
                    onShape={tray.setShapeKey}
                    onMissing={tray.markMissing}
                    onDismissNote={tray.dismissNote}
                    onMark={tray.setMask}
                    onUnmark={tray.clearMask}
                  />
                }
                blockReason={editing ? submitBlock(tray.items, tray.cap) : null}
                starterAvailable={!prompt.trim()}
                fromPrompt={fromPrompt}
                onClearFrom={() => setFromPrompt(null)}
                onOpenFrom={fromPrompt ? () => promptLinks.open(fromPrompt.promptId) : undefined}
                onHelpWrite={() => askBuilder((seq) => ({ seq, kind: "help-edit", pictures: trayPictures }))}
                helpWriteProblem={helpWriteProblem}
                onFiles={handleFiles}
                onStarter={applyStarter}
                onPromptFocus={() => {
                  caretKnown.current = true;
                }}
                onPrompt={(text) => {
                  setPrompt(text);
                  if (formProblem) setFormProblem(null);
                }}
                onMode={(mode) => setOptions({ ...options, mode })}
                onScale={(scale: Scale) => changeOptions({ ...options, scale })}
                onOpenOptions={() => setOptionsOpen(true)}
                onSubmit={() => void submit()}
                onDraft={() => void submitDraft()}
                onTryEvery={() => void submitEveryModel()}
                tryingEvery={tryingAll}
              />
              <QueueBar status={status} />
              <UpscalePicture busy={upscaling} onFiles={upscaleFiles} />
              {filterBar}
              <section className="timeline" aria-label="Your runs">
                {!runsReady ? (
                  problem ?? <p className="loading" role="status">Loading your runs…</p>
                ) : imageRuns.length === 0 ? (
                  emptyFor("image")
                ) : (
                  imageRuns.map((run) => {
                    const id = run.id;
                    // In Deleted, a run that is in the history but has pictures of its own in the bin is one card of those pictures (DESIGN.md §33.1); a run that
                    // is itself in the bin, and every run in the other views, is an ordinary card
                    if (filter.deleted === true && run.deleted_at === null) {
                      return <BinnedItemsCard key={id} run={run} now={now} projectName={nameOfProject(run.project_id)} handlers={binnedHandlers} />;
                    }
                    return (
                      <RunCard
                        key={id}
                        run={run}
                        now={now}
                        workerState={status?.worker.state ?? null}
                        worker={status?.worker ?? null}
                        canEdit={canEdit}
                        making4k={making4k}
                        enlarging={enlarging}
                        enlargeWaiting={enlargeWaiting}
                        transient={transient(run)}
                        viewScope={viewScope}
                        projects={projectControls}
                        upscaler={caps?.upscaler ?? null}
                        onReuse={() => reuse(run)}
                        onRegenerateLarger={() => void regenerateLarger(run)}
                        onMake4K={(image) => void make4k(image)}
                        onEnlarge={(image) => void enlargeImage(image)}
                        onBeforeAfter={() => {
                          const pair = beforeAfter(run);
                          if (!pair) return;
                          setBasket([pair.before, pair.after]); // the picture that was edited, and what came out, in the A/B compare (DESIGN.md §43.5): nothing is changed or kept by looking
                          setReplaceOffered(false);
                          setComparing(true);
                        }}
                        onEditThis={() => {
                          const result = viewerItems(run).find((item) => item.kind === "result");
                          if (result) editThis(viewerKnown(run, result), false);
                        }}
                        canAnimate={!!caps.video.available}
                        onAnimateThis={() => {
                          const result = viewerItems(run).find((item) => item.kind === "result");
                          if (result) animateThis(viewerKnown(run, result), run, false);
                        }}
                        onRetry={() => void retry(run)}
                        onCancel={() => requestCancel(run)}
                        onToggleKeep={() => void toggleKeep(run)}
                        onRestore={() => void restore(run, true)}
                        onDelete={() => setPendingDelete(run)}
                        onCopy={() => void copy(run)}
                        onOpenImage={(index) => setLightbox({ runId: id, index })}
                        onMoreLikeThis={() => openMoreLikeThis(run, null)}
                        onShowFamily={(family) => changeFilter(withFamily(filter, family))}
                      />
                    );
                  })
                )}
                {more && (
                  <button type="button" className="button load-more" onClick={() => void loadOlder()} disabled={loadingOlder}>
                    {loadingOlder ? "Loading…" : "Load older runs"}
                  </button>
                )}
              </section>
              <OptionsDrawer
                open={optionsOpen}
                onOpenChange={setOptionsOpen}
                caps={caps}
                options={options}
                trayCount={tray.items.length}
                hasAlphaInput={tray.items.some((item) => item.hasAlpha)}
                onChange={changeOptions}
                onReset={() => changeOptions(defaultOptions(serverCaps!))}
                onModel={(id) => changeOptions(chooseImageModel(options, id, serverCaps!))}
                looks={serverCaps?.creative ? looks : undefined}
                onManageLooks={() => setLooksOpen(true)}
                onLookAgain={() => void lookAgain()}
                lookingAgain={lookingAgain}
              />
              {serverCaps?.creative && (
                <LooksDialog open={looksOpen} onOpenChange={setLooksOpen} looks={looks} limits={serverCaps.creative.looks} chosenId={options.lookId} onChoose={(id) => changeOptions({ ...options, lookId: id })}
                  onChanged={refreshLooks} pictures={lookPictures} canDescribe={describeReady} describeNote={describeNote} thumbOf={(id) => `/api/images/${id}/thumb`} />
              )}
              </div>
              <DirectorPanel hidden={tab !== "director"} caps={serverCaps!} sessions={creativeSessions} looks={looks} musicRuns={musicRuns} push={push}
                modelName={caps?.chosen_model?.name ?? "Qwen-Image 2.1"} imageModel={options.imageModel} aspect={options.aspect !== "custom" && caps?.aspect_ratios[options.aspect] ? options.aspect : (caps?.defaults.aspect_ratio ?? "16:9")} />
              <MusicPanel
                hidden={tab !== "music"}
                caps={serverCaps!}
                status={status}
                store={store}
                runs={musicRuns}
                runsReady={runsReady}
                filterBar={filterBar}
                loadProblem={problem}
                empty={emptyFor("music")}
                isTransient={transient}
                viewScope={viewScope}
                projects={projectControls}
                deletedView={filter.deleted === true}
                binned={binnedHandlers}
                more={more}
                loadingOlder={loadingOlder}
                now={now}
                push={push}
                fill={promptUse.musicFill}
                onRun={(run: MusicRun) => dispatch({ type: "runUpsert", run })}
                onLoadOlder={() => void loadOlder()}
                onCancel={requestCancel}
                onToggleKeep={(run) => void toggleKeep(run)}
                onRestore={(run) => void restore(run, true)}
                onDelete={setPendingDelete}
                onDeleteTrack={(run, track, position, of) => askDeleteItem(run, "track", track, position, of)}
                onCopy={(run) => void copy(run)}
              />
              <SpeechPanel hidden={tab !== "speech"} caps={serverCaps!} store={store} push={push} jobs={speechJobs} onEngine={setSpeechEngine} worker={status?.worker ?? null} onQueued={(run) => dispatch({ type: "runUpsert", run })}
                history={{
                  status, runs: speechRuns, runsReady, filterBar, loadProblem: problem, empty: emptyFor("speech"), isTransient: transient, viewScope, projects: projectControls, more, loadingOlder, now,
                  onLoadOlder: () => void loadOlder(), onCancel: requestCancel, onContinue: (run) => void continueReading(run), onRestore: (run) => void restore(run, true), onDelete: setPendingDelete,
                  onListen: (run) => setListening((now) => ({ id: run.id, turn: (now?.turn ?? 0) + 1 })),
                }} reader={reader} />
              <VideoPanel hidden={tab !== "video"} caps={serverCaps!} status={status} store={store} runs={videoRuns} runsReady={runsReady} filterBar={filterBar} loadProblem={problem} empty={emptyFor("video")}
                isTransient={transient} viewScope={viewScope} projects={projectControls} more={more} loadingOlder={loadingOlder} now={now} push={push} choices={videoChoices} animate={animate}
                pasteRef={videoPaste} onRun={(run: VideoRun) => dispatch({ type: "runUpsert", run })} onLicenceChanged={refreshCaps} onLoadOlder={() => void loadOlder()}
                onCancel={requestCancel} onToggleKeep={(run) => void toggleKeep(run)} onRestore={(run) => void restore(run, true)} onDelete={setPendingDelete} onOpen={(run) => setVideoView(run.id)} />
              <BuilderPanel hidden={tab !== "builder"} caps={serverCaps!} projects={projects} push={push} onWorking={setBuilderWorking} tick={builderTick} attachRef={builderAttach} command={builderCommand} history={historyPictures}
                integration={{ onUse: promptUse.useIn, onGenerate: (using) => void promptUse.generate(using, false), onQuick: (using) => void promptUse.generate(using, true) }} />
              <VectorPanel
                hidden={tab !== "vector"}
                caps={serverCaps!}
                status={status}
                store={store}
                runs={vectorRuns}
                runsReady={runsReady}
                filterBar={filterBar}
                loadProblem={problem}
                empty={emptyFor("vector")}
                isTransient={transient}
                viewScope={viewScope}
                projects={projectControls}
                inDeletedView={filter.deleted === true}
                binnedHandlers={binnedHandlers}
                more={more}
                loadingOlder={loadingOlder}
                now={now}
                push={push}
                fill={promptUse.vectorFill}
                onRun={(run) => dispatch({ type: "runUpsert", run })}
                onLoadOlder={() => void loadOlder()}
                onOpenVersion={(run, index) => setVectorView({ runId: run.id, index })}
                onCopySvg={(item) => void copyVectorSvg(item)}
                onCancel={requestCancel}
                onToggleKeep={(run) => void toggleKeep(run)}
                onRestore={(run) => void restore(run, true)}
                onDelete={setPendingDelete}
              />
            </>
          )}
        </main>
        <VectorViewer
          run={vectorViewRun}
          index={vectorView?.index ?? 0}
          readOnly={!!vectorView?.binned || !!vectorViewRun?.deleted_at}
          pngRange={caps ? pngRange(caps.limits.vector) : VECTOR_PNG_RANGE}
          notice={vectorView?.notice ?? null}
          onIndex={(index) => setVectorView((current) => (current ? { ...current, index, notice: undefined } : current))}
          onCopySvg={(item) => void copyVectorSvg(item)}
          onDeleteVersion={(item, position, of) => vectorViewRun && askDeleteItem(vectorViewRun, "vector", item, position, of)}
          onClose={() => setVectorView(null)}
        />
        <VideoViewer run={videoViewRun} onClose={() => setVideoView(null)} />
        <Lightbox
          run={lightboxRun}
          index={lightbox?.index ?? 0}
          notice={lightbox?.notice ?? null}
          canEdit={canEdit}
          canAnimate={!!caps?.video.available}
          readOnly={!!lightbox?.binned || !!lightboxRun?.deleted_at}
          making4k={making4k}
          enlarging={enlarging}
          enlargeWaiting={enlargeWaiting}
          upscaler={caps?.upscaler ?? null}
          onMake4K={(image) => void make4k(image)}
          onEnlarge={(image) => void enlargeImage(image)}
          onEditThis={(image) => editThis(image, true)}
          onAnimateThis={(image, run) => animateThis(image, run, true)}
          onDeletePicture={(image, position, of) => lightboxRun && askDeleteItem(lightboxRun, "image", image, position, of)}
          onIndex={(index) => setLightbox((current) => (current ? { ...current, index, notice: undefined } : current))}
          onRegenerateLarger={(image) => lightboxRun && void regenerateLarger(lightboxRun, image)}
          onMoreLikeThis={(image) => lightboxRun && openMoreLikeThis(lightboxRun, image)}
          inCompare={(imageId) => basket.some((item) => item.imageId === imageId)}
          replaceOffered={replaceOffered}
          onToggleCompare={toggleCompare}
          onReplaceCompare={replaceCompare}
          onClose={() => { setLightbox(null); setReplaceOffered(false); }}
        />
        <MoreLikeThisDialog target={moreTarget} caps={caps} error={moreError} making={moreMaking} onMake={(ask) => void makeMoreLikeThis(ask)}
          onClose={() => { setMoreTarget(null); setMoreError(null); }} />
        <CompareBar count={comparePictures.length} onCompare={() => setComparing(true)} onClear={() => { setBasket([]); setReplaceOffered(false); setComparing(false); }} />
        <CompareView open={comparing} first={comparePictures[0] ?? null} second={comparePictures[1] ?? null}
          onSwap={() => setBasket((current) => basketSwap(current))} onKeep={keepFromCompare} onClose={() => setComparing(false)} />
        <ConfirmCancel run={pendingCancel} onBack={() => setPendingCancel(null)} onConfirm={confirmCancel} />
        <ConfirmDelete run={pendingDelete} binDays={binDays} projectName={nameOfProject(pendingDelete?.project_id ?? null)} onCancel={() => setPendingDelete(null)} onConfirm={() => void confirmDelete()} />
        <ConfirmDeleteItem ask={pendingItem} binDays={binDays} projectName={nameOfProject(pendingItem?.run.project_id ?? null)} onCancel={() => setPendingItem(null)} onConfirm={() => void confirmDeleteItem()} />
        <ConfirmEmptyBin open={pendingEmptyBin} bin={binTotals} wholeBin={filter.project !== null}
          onCancel={() => setPendingEmptyBin(false)} onConfirm={() => void confirmEmptyBin()} />
        <ProjectsDialog open={managingProjects} projects={projects} nameMax={projectNameMax} onClose={() => setManagingProjects(false)}
          onCreate={createProject} onRename={renameProject} onDelete={deleteProject} />
        <Toasts toasts={toasts} onDismiss={dismiss} />
      </ImageModelNamesContext.Provider>
      </EngineTitlesContext.Provider>
      </AnnotationsContext.Provider>
    </PromptLinksContext.Provider>
  );
}
