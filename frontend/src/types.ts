import type { BuilderCaps, BuilderLimits } from "./builderTypes";
import type { CreativeCaps } from "./creative";
import type { ReadingInfo, ReadingVoice, SourceInfo, SpeechCaps, SpeechLicence, SpeechLimits } from "./speechTypes";
// JSON shapes returned by the backend (backend/studio/serialize.py, api.py, jobs.py).

/** Pictures are made in one of two modes; music (DESIGN.md §26), vector (§31), speech (§38) and video (§46) are more kinds of run, each on its own tab. */
export type ImageMode = "generate" | "edit";
export type Mode = ImageMode | "music" | "vector" | "speech" | "video";
/** The four models the studio can hold, one at a time (DESIGN.md §26.4, §38.3, §46.6). A Vector run is drawn by the image model, so it has no model of its
 *  own: on the Vector tab the model pill and the Load / Unload button act on "image" (§31.12.8). "speech" and "video" are one engine in one variant, which the worker's
 *  status names (`engine`, `variant`). */
export type ModelName = "image" | "music" | "speech" | "video";
export type RunStatus = "queued" | "running" | "done" | "failed" | "canceled";
export type WorkerState = "unloaded" | "loading" | "ready" | "busy" | "error" | "unavailable";

/** What an input image is for. Only "reference" is used until local edits (DESIGN.md §21.5). */
export type InputRole = "reference" | "marked" | "mask";

export interface RunOptionsSnapshot {
  width: number | null;
  height: number | null;
  steps: number;
  seed: number;
  seed_was_random: boolean;
  num_images: number;
  negative_prompt: string | null;
  cfg_scale: number | null;
  transparent: boolean;
  draft?: boolean; // a small, quick try (DESIGN.md §22.2); absent on runs made before version 1.3
  full?: FullSize | null; // the size and steps this run stands in for (DESIGN.md §23.1); absent before 1.4, null at full size
  resolution?: number | null; // Edit: 1024 or 2048; null for Generate
  shape_from?: number | null; // Edit with Size on Auto: the 1-based image the result follows, when one was chosen
  roles?: InputRole[]; // the inputs' roles, in order (Edit)
  local_edit?: LocalEdit | null; // Edit only: only the region the mask marks was changed (DESIGN.md §48); absent on every other run
  image_model?: string; // the id of the image model when it was not the studio's own, Qwen-Image 2.1 (DESIGN.md §52.5); absent on every run of that one, so on every run made before 1.32
  look?: { id: string; name: string }; // the saved look whose words were added to the prompt (DESIGN.md §53.4); absent on a run made without one
  seed_spread?: boolean; // which rule gave the pictures their seeds (DESIGN.md §57): true = the first has the seed above and the others far from it and from each other; false or ABSENT = `seed`, `seed + 1`, ... (every run made before 1.32)
}

/** A local edit as the server records it: which picture of the edit was edited (1-based), and the edge (pixels of that picture beyond the marked line that are the model's, and the fade after). */
export interface LocalEdit {
  base: number;
  grow: number;
  feather: number;
}

export interface FullSize {
  width: number;
  height: number;
  steps: number;
}

/** How a 4K copy was made: `resize` is Make 4K (a standard resize), `model` is Enlarge (an upscaler model, DESIGN.md §28). */
export type FourKMethod = "resize" | "model";

/** The 4K copy of an image, once made (DESIGN.md §27). It is a file beside the image, so it is just a size and a link. */
export interface FourK {
  width: number;
  height: number;
  bytes: number;
  method: FourKMethod;
  url: string;
  download_url: string;
}

/** What Make 4K would make of a picture (DESIGN.md §27.3): its size, and whether a 16:9 (or 9:16) picture is trimmed to the frame. */
export interface FourKSize {
  width: number;
  height: number;
  trimmed: boolean;
}

/** What Enlarge would make of a picture (DESIGN.md §28.2): the size, and how many x2 passes of the model it takes (1 or 2). */
export interface EnlargeSize extends FourKSize {
  passes: number;
}

/** A picture's TIFF master (DESIGN.md §49.4): present ONLY on a picture that has one. The picture's own `url` is then the preview PNG (at most 2048 pixels on its long side); the master is the
 *  file the studio keeps exactly as it came or as a local edit made it, and `download_url` sends it. */
export interface MasterFile {
  bytes: number;
  url: string;
  download_url: string;
}

/** What the server found in a TIFF that was just uploaded (DESIGN.md §49.4). `profile` is the embedded colour profile's name, when it has one and it can be read. */
export interface MasterFacts {
  bytes: number;
  bits: number; // 8 or 16 bits for each of red, green and blue
  megapixels: number;
  profile: string | null;
  has_profile: boolean;
}

/** What a picture the studio holds says about Make 4K and Enlarge: a result (ImageInfo) or an edit's source (RunInput) alike. A picture that has a TIFF master (`master`) is offered neither. */
export interface FourKTarget {
  master?: MasterFile;
  id: string;
  can_4k: boolean; // the server's rule for whether Make 4K is offered for this picture
  four_k_size: FourKSize | null; // what it would make; null when it is not offered
  can_enlarge: boolean; // the server's rule for whether Enlarge is offered (whether or not the model is installed)
  enlarge_size: EnlargeSize | null; // what it would make; null when it is not offered
  four_k: FourK | null; // its 4K copy, once made, by either
}

export interface ImageInfo extends FourKTarget {
  idx: number;
  seed: number;
  width: number;
  height: number;
  has_alpha: boolean;
  url: string;
  thumb_url: string | null;
  download_url: string;
}

/** An image an edit was given: its place in the order the model sees them (1 = "image 1"). */
export interface RunInput extends FourKTarget {
  position: number;
  role: InputRole;
  id: string;
  width: number;
  height: number;
  has_alpha: boolean;
  url: string;
  thumb_url: string | null;
}

export type MusicStage = "compose" | "render" | "finish";
/** A Vector run's two stages (DESIGN.md §31.12.5): the model draws the picture, then the clean-up traces it into layers. */
export type VectorStage = "draw" | "trace";

/** The stages of a clip (DESIGN.md §46.8), in the order they happen: the LTX program's own steps. `denoise` and `refine` are the two passes of the model and count steps (8, then 3). */
export type VideoStage = "start" | "text" | "denoise" | "upscale" | "refine" | "decode" | "write";

export interface Progress {
  image: number; // the picture (or the track, or the vector version) being made, 1-based
  of: number;
  step: number;
  steps: number;
  stage?: MusicStage | VectorStage | VideoStage; // music: composing (frame by frame), rendering (steps), finishing. Vector: drawing, tracing. Video: its stages. Pictures send none.
}

/** A project folder (DESIGN.md §32): a name that runs are filed under, with how many runs of each tab it holds (runs in the bin are not counted). */
export interface Project {
  id: string;
  name: string;
  created_at: string;
  // `vector` is optional because the list of projects was written before Vector (§32.4) and §31.12 does not say whether it counts them: the page
  // treats a missing number as "not known" and never shows it as 0 (see FilterBar and `projectContents`).
  counts: { image: number; music: number; vector?: number; speech?: number; video?: number; prompts?: number; chats?: number };
}

/** Where a run came from when it was made from a saved prompt (DESIGN.md §37.3 rule 3): the prompt, the version, whether the prompt is in the bin or gone (then `title` may be null),
 *  and whether the words the run sent are not those of the version. */
export interface PromptRef {
  id: string;
  title: string | null;
  version: number;
  deleted: boolean;
  edited: boolean;
}

/** What a run is asked to be made from (DESIGN.md §37.4). */
export interface PromptRunRef {
  prompt_id: string;
  version: number;
}

/** Any create body, with the saved prompt it is made from (DESIGN.md §37.4). A wrapper and not a field of the three bodies, which the contract pins key for key. */
export type WithPromptRef<T> = T & { prompt_ref?: PromptRunRef };

/** The two kinds of More like this (DESIGN.md §43.3): `seeds` makes more takes of the same words with new seeds; `picture` is an edit of the picked picture. */
export type VariationHow = "seeds" | "picture";

/** What the server says of a run that was made More like this of another (§43.6): where it came from, and what has become of that run. `image_id` is the picture that was on the screen
 *  when the button was pressed, or null when it was pressed on a card. `source.prompt` is the source's words (null once it is deleted for good), and `state` says whether it is still in the
 *  history, is in the bin, or is gone. */
export interface VariationLink {
  run_id: string;
  image_id: string | null;
  how: VariationHow;
  source: { prompt: string | null; state: "present" | "in_bin" | "gone" };
}

/** What a run is asked to be made More like this of (§43.6). */
export interface VariationRunRef {
  run_id: string;
  image_id: string | null;
  how: VariationHow;
}

/** Any create body, with the run it is More like this of. A wrapper, like `WithPromptRef`, so the bodies the contract pins key for key stay as they are. */
export type WithVariation<T> = T & { variation_of?: VariationRunRef };

/** What every run has, pictures or music. */
interface RunBase {
  id: string;
  status: RunStatus;
  prompt: string;
  effective_prompt: string;
  model_id: string;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  error: { message: string; hint: string | null } | null;
  pinned: boolean; // "Keep": never expires
  expires_at: string | null; // when it will be deleted automatically; null if kept, pending, in the bin, or expiry is off
  deleted_at: string | null; // when it went to the bin (DESIGN.md §30); null if it is not there
  purge_at: string | null; // when it will be deleted for good; null if it is not in the bin
  project_id: string | null; // the project it is filed in (DESIGN.md §32); null if it is in none. A filed run is always kept.
  prompt_ref: PromptRef | null; // the saved prompt and version it was made from (DESIGN.md §37.3 rule 3), else null
  tags: string[]; // the person's own tags on the run, A to Z (DESIGN.md §45); on every kind of run
  notes: string; // the person's note on the run: "" for none
  queue_position: number | null;
  progress: Progress | null;
  canceling: boolean; // running, and the user has asked it to stop (it stops at the next step)
}

/** A result picture that is in the bin on its own (DESIGN.md §33.3): as any picture, with when it went and when it will be deleted for good. */
export interface BinnedImage extends ImageInfo {
  deleted_at: string;
  purge_at: string | null; // null when there is no bin
}

export interface ImageRun extends RunBase {
  mode: ImageMode;
  options: RunOptionsSnapshot;
  lyrics: null;
  inputs: RunInput[]; // an edit's images, in order; empty for Generate
  images: ImageInfo[]; // the result pictures that are NOT in the bin: what the card and the viewer show, numbered by position (§33.1)
  binned_images: BinnedImage[]; // the ones that are; empty for a run that is itself in the bin, whose card shows what it has (§33.2 item 5)
  tracks: [];
  binned_tracks: [];
  vectors: []; // always present, and empty, on a run that is not a Vector run (§31.12.7)
  binned_vectors: [];
  // Only a picture run has these three (§43.6); a server from before 1.24 sends none of them, so each may be missing
  variation_of?: VariationLink | null; // what this run is More like this of, else null
  family_id?: string | null; // the first run of its family, else null: the id the family view asks for
  variation_count?: number; // how many variations this run has in the history (0 for a run that is not a family's first)
}

/** One finished track of a music run (DESIGN.md §26.3). `seconds` is what the model really made. */
export interface TrackInfo {
  id: string;
  idx: number;
  seed: number;
  seconds: number;
  sample_rate: number;
  channels: number;
  bytes: number;
  url: string;
  download_url: string;
}

/** What a music run used (DESIGN.md §26.5). `fields` is what the page's boxes said, kept for Reuse. */
export interface MusicOptionsSnapshot {
  music_model?: string; // which of the music models made it (DESIGN.md §51); a run from before 1.31 has none: MiniMax-Music3 made it
  duration: number;
  steps: number;
  seed: number;
  seed_was_random: boolean;
  seed_spread?: boolean; // which rule gave the versions their seeds (DESIGN.md §57): true = the first has the seed above, the others are far from it; false or ABSENT = `seed`, `seed + 1`, ... (every run made before 1.32)
  tracks: number;
  instrumental: boolean;
  fields: Record<string, string>;
}

/** A track that is in the bin on its own (DESIGN.md §33.3): as any track, with when it went and when it will be deleted for good. */
export interface BinnedTrack extends TrackInfo {
  deleted_at: string;
  purge_at: string | null;
}

export interface MusicRun extends RunBase {
  mode: "music";
  options: MusicOptionsSnapshot;
  lyrics: string | null; // null for an instrumental track
  inputs: [];
  images: [];
  binned_images: [];
  tracks: TrackInfo[]; // the tracks that are not in the bin, numbered by position (DESIGN.md §33.1)
  binned_tracks: BinnedTrack[]; // the ones that are; empty for a run that is itself in the bin
  vectors: [];
  binned_vectors: [];
}

// ------------------------------------------------------------------ Vector (DESIGN.md §31, version 1.17)
// These shapes are the keys of `backend/tests/vector_contract.json`; `vector.test.tsx` checks that every key of the fixture is in them and the other
// way round, so the page and the server cannot drift apart without a test failing.

export type VectorKind = "silhouette" | "flat" | "line"; // Silhouette or stencil, Flat colour art, Line art (§31.3)
export type VectorLayersBy = "colour" | "shape";
export type VectorArrangement = "side_by_side" | "stacked";
/** Which colour is the back sheet of a stacked run (DESIGN.md §35.3 item 11): the most ink (today's rule), the least, or the first ink of the form's list. */
export type VectorStackOrder = "area_desc" | "area_asc" | "palette";
/** What the clean-up does with a stroke narrower than the smallest feature (DESIGN.md §41.3): widen it to the smallest feature (`thicken`) or remove it (`drop`). */
export type VectorThinLines = "thicken" | "drop";

/** What a Vector run asked for, and what the server added when it made it. This is what Reuse and Retry restore (§31.12.6). */
export interface VectorOptionsSnapshot {
  colours: number; // 2 to 8, white included (§31.7 answer 2b)
  palette: string[]; // the INK colours only: uppercase #RRGGBB, never white, at most colours - 1; fewer means the picture chose the rest
  kind: VectorKind;
  width_mm: number;
  height_mm: number;
  layers_by: VectorLayersBy;
  arrangement: VectorArrangement;
  stack_order?: VectorStackOrder; // a run made in 1.17 has none: it was `area_desc` (§35.4)
  bleed_mm: number;
  min_feature_mm: number;
  kerf_mm: number;
  thin_lines?: VectorThinLines; // a run made before 1.23 has none: its thin parts were removed, as `drop` does (§41.3)
  steps: number;
  seed: number;
  num_images: number; // the versions
  recipe: string; // the words that were sent to the model: the page's edited text, or what the server built
  seed_was_random: boolean;
  seed_spread?: boolean; // which rule gave the drawings their seeds (DESIGN.md §57): true = the first has the seed above, the others are far from it; false or ABSENT = `seed`, `seed + 1`, ... (every run made before 1.32)
  negative: string; // the fixed negative text
  draw_width: number; // the size of the picture the model drew, in pixels
  draw_height: number;
}

/** A line the clean-up reports on a version: something removed, or something that needs a look (`code` is for programs, `message` for people). */
export interface VectorNote {
  code: string;
  message: string;
}

/** One layer of a vector, as the check reports it (§31.12.3 item 3). In shape mode `colour` is a label from a fixed list and `picture_colour` is what
 *  the picture had; by colour they are close but not the same. */
export interface VectorLayer {
  index: number; // 1-based; layer 1 has the most ink, so it is the bottom of a stack
  id: string; // layer-2-red
  name: string; // Layer 2 (red)
  colour: string; // #RRGGBB, exact, and the file's own
  picture_colour: string;
  paths: number;
  length_mm: number; // the total cut length of the layer, a rough idea of the time
  height?: number; // how many sheets high this colour stands: its number when stacked (the back sheet is 1), else 1. A 1.17 run has none (§35.4)
}

/** The check of one version (§31.4): what the clean-up found and did. */
export interface VectorCheck {
  colours_asked: number;
  colours_found: number; // white included
  white: boolean; // white is among the colours found (it is the bare material and has no layer)
  size_mm: [number, number];
  layers_by: VectorLayersBy;
  arrangement: VectorArrangement;
  stack_order?: VectorStackOrder | null; // the order used when stacked by colour, else null; a 1.17 run has none (§35.4)
  svg_bytes: number;
  layers: VectorLayer[];
  smallest_feature_mm: number | null; // the smallest feature that remains; null if the clean-up found none
  removed: { specks: number; thin_parts: number };
  thin_lines?: VectorThinLines; // what was asked of thin strokes; a check made before 1.23 has none (§41.3)
  widened?: number; // how many thin lines were widened to the smallest feature (0 for `drop`); none before 1.23
  mm_per_pixel: number;
  notes: VectorNote[];
}

/** One finished version of a Vector run. The URLs come from the server and are used as given (the page builds none, except the PNG size). */
export interface VectorItem {
  id: string;
  idx: number; // 0-based place in the run
  seed: number;
  width_mm: number;
  height_mm: number;
  colours: number; // found, white included
  layers: number;
  bytes: number;
  check: VectorCheck;
  url: string; // the combined SVG: never put in the page as markup, only in an <img> or fetched as text to copy
  download_url: string;
  zip_url: string;
  png_url: string;
  png_download_url: string;
  preview_url: string; // a PNG made from the SVG, for the card's <img>
  drawing_url: string; // the picture the image model drew, which this was traced from: shown beside the vector in the viewer (DESIGN.md §35.2)
  drawing_download_url: string;
  layer_urls: string[]; // each layer's own SVG, in order from layer 1, for the stack view (§35.4)
}

/** A version that is in the bin on its own (DESIGN.md §35.4): as any version, with when it went and when it will be deleted for good. */
export interface BinnedVectorItem extends VectorItem {
  deleted_at: string;
  purge_at: string | null; // null when there is no bin
}

export interface VectorRun extends RunBase {
  mode: "vector";
  options: VectorOptionsSnapshot;
  lyrics: null;
  inputs: [];
  images: [];
  binned_images: []; // a Vector run has no pictures of its own
  tracks: [];
  binned_tracks: [];
  vectors: VectorItem[]; // the versions that are NOT in the bin: what the card and the viewer show, numbered by position (§35.4)
  binned_vectors: BinnedVectorItem[]; // the ones that are; empty for a run that is itself in the bin
}

/** What a reading records of itself in `options` (DESIGN.md §38.6): the engine and voice it was made with, and where its text came from. */
export interface SpeechOptionsSnapshot {
  task: "reading" | "sample" | "design";
  engine: string;
  engine_title?: string;
  variant: string;
  voice: ReadingVoice;
  style?: string | null;
  language?: string | null;
  source?: SourceInfo | null;
  title?: string | null;
  pause_ms?: number;
  licence?: SpeechLicence;
  sample_rate?: number;
  chars?: number;
  /** The pronunciation entries this reading's words use, as they were when it was made, and how many words they changed (DESIGN.md §44.3): the reading keeps them. */
  pronunciations?: { word: string; say: string; match_case: boolean }[];
  pronunciation_uses?: number;
  /** The speakers of the reading and the voice of each (§44.5): `voice` null means the main voice; `styleable` says whether the voice takes a style note. */
  speakers?: { name: string; voice: ReadingVoice | null; styleable: boolean }[];
}

/** A reading (DESIGN.md §38.9). The short jobs behind a voice sample or a voice being designed are speech runs too, but they are `hidden` and no list or
 *  count has them: the page learns of them from the `speech.job` event, and never as a run. */
export interface SpeechRun extends RunBase {
  mode: "speech";
  options: SpeechOptionsSnapshot;
  lyrics: null;
  inputs: [];
  images: [];
  binned_images: [];
  tracks: [];
  binned_tracks: [];
  vectors: [];
  binned_vectors: [];
  hidden: boolean;
  reading: ReadingInfo | null; // null for a hidden job
}

// ------------------------------------------------------------------ Video (DESIGN.md §46, version 1.27)
/** The clip a finished video run made (DESIGN.md §46.10): the numbers are what ffprobe found in the file. `url` is the MP4, which answers `Range`, so a player can seek. */
export interface VideoInfo {
  id: string;
  url: string;
  download_url: string;
  poster_url: string;
  thumb_url: string | null;
  width: number;
  height: number;
  fps: number;
  frames: number;
  seconds: number;
  seed: number;
  has_audio: boolean;
  audio_channels: number | null;
  audio_rate: number | null;
  bytes: number;
  note: string | null; // anything the checks found that the person should know ("This clip has no sound track.")
}

/** What a video run used (DESIGN.md §46.9). `seconds` is as asked, `frames` as made (8n + 1). `start` is the start picture (image mode), which is the run's first input. */
export interface VideoOptionsSnapshot {
  mode: "text" | "image";
  quality: string;
  engine: string;
  variant: string;
  width: number;
  height: number;
  seconds: number;
  frames: number;
  fps: number;
  seed: number;
  seed_was_random: boolean;
  sound: string;
  keep_sound: boolean;
  segments: number;
  start: { image: number; frame: number; strength: number } | null;
}

export interface VideoSegment {
  idx: number;
  status: RunStatus;
  seconds: number;
}

/** A clip (DESIGN.md §46.10). It has no pictures, tracks or versions of its own; its start picture is `inputs[0]`. */
export interface VideoRun extends RunBase {
  mode: "video";
  options: VideoOptionsSnapshot;
  lyrics: null;
  inputs: RunInput[];
  images: [];
  binned_images: [];
  tracks: [];
  binned_tracks: [];
  vectors: [];
  binned_vectors: [];
  video: VideoInfo | null; // null until the clip exists
  segments: VideoSegment[];
}

export type Run = ImageRun | MusicRun | VectorRun | SpeechRun | VideoRun;

export const isMusicRun = (run: Run): run is MusicRun => run.mode === "music";
export const isVectorRun = (run: Run): run is VectorRun => run.mode === "vector";
export const isSpeechRun = (run: Run): run is SpeechRun => run.mode === "speech";
export const isVideoRun = (run: Run): run is VideoRun => run.mode === "video";
export const isImageRun = (run: Run): run is ImageRun => run.mode === "generate" || run.mode === "edit";

/** How far the load that is under way has got (DESIGN.md §39.3): `worker.progress`, `null` when no load is, absent from an older server. */
export interface LoadProgress {
  phase: "starting" | "downloading" | "loading"; // starting: the worker process has not reported yet
  done_bytes: number; // what of the model is in the cache now (0 when there is nothing to look at)
  total_bytes: number | null; // the size to expect, or null when it is not known or would not fit what is fetched
  elapsed_s: number; // seconds since the load began
  after: string | null; // the model key that was unloaded to make room: "image", "music" or "speech:<engine>:<variant>"
}

export interface WorkerStatus {
  state: WorkerState;
  detail: string | null;
  hint: string | null;
  pipeline: string;
  model: ModelName; // the model the worker holds, or last tried to load (DESIGN.md §26.3)
  engine?: string | null; // for the speech model: which engine and variant it is (DESIGN.md §38.3); null for the other two, absent from an older server
  variant?: string | null;
  pid: number | null;
  unload_at: string | null;
  idle_timeout_min: number; // 0 = unload as soon as the queue is empty, so loading ahead of time is not offered (§25)
  device: { name?: string; capability?: string; torch?: string; cuda?: string | null } | null;
  probe: string | null;
  progress?: LoadProgress | null; // while the model loads (DESIGN.md §39)
}

export interface Status {
  version: string;
  worker: WorkerStatus;
  // enlarge_waiting: images whose Enlarge is waiting for the GPU (DESIGN.md §28.3); order: the waiting runs in the order they will be worked on, which tells a page that the
  // order changed when nothing else did (§40.5; an older server does not send it)
  queue: { running: string | null; queued: number; cap: number; enlarge_waiting: string[]; order?: string[]; paused?: boolean };  // paused: the queue starts nothing new (DESIGN.md §47.5)
  memory: { total_gb?: number; available_gb?: number; min_free_gb: number | null; music_min_free_gb: number | null; video_min_free_gb?: number | null; worker_rss_gb: number | null };
}

/** What the Queue panel says of one job (DESIGN.md section 40.4): `kind` is the model it needs, `movable` is false once it has started (and for the job that is going),
 *  `position` is its place among the waiting jobs (null for the job that is going). */
export type QueueKind = "image" | "music" | "vector" | "speech" | "video" | "voice";
export interface QueueItem {
  id: string;
  kind: QueueKind;
  title: string;
  draft: boolean;
  movable: boolean;
  position: number | null;
  // what 1.28 adds (DESIGN.md §47.3); every one is optional, null where nothing made here says: `estimate_s` how long the job takes, `eta_s` for a waiting job the seconds from now at which
  // it should be done, `model_change` whether it needs a different model from the job before it, and for the job that is going `elapsed_s` and `remaining_s`
  estimate_s?: number | null;
  eta_s?: number | null;
  model_change?: boolean;
  elapsed_s?: number;
  remaining_s?: number | null;
}
/** `GET /api/queue`, and the answer to every queue action: the job that is going and the waiting jobs in order, whether the queue is paused, the seconds until the line is done
 *  (null while any job's time is not known) and how many times the model in memory has to change along it (DESIGN.md §47.3). */
export interface QueueListing {
  running: QueueItem | null;
  queued: QueueItem[];
  cap: number;
  paused?: boolean;
  total_s?: number | null;
  model_changes?: number;
}
/** What `POST /api/queue/group` did (§47.7): `previous_order` is what `POST /api/queue/order` puts back. */
export interface QueueGrouped {
  changed: boolean;
  before: number;
  after: number;
  previous_order: string[];
}
export interface QueueGroupAnswer extends QueueListing {
  grouped: QueueGrouped;
}
/** `POST /api/queue/move`: the waiting job to move, and the waiting job to put it before or after (one of the two). */
export interface QueueMove {
  id: string;
  before?: string;
  after?: string;
}

export interface Range {
  min: number;
  max: number;
}

/** The video licence the person must acknowledge before the first clip (DESIGN.md §46.7). `summary` is the model card's own words and is shown marked as a summary; `url` is the binding text. */
export interface VideoLicence {
  name: string;
  summary: string;
  url: string;
  revision: string;
  statement: string;
  noncommercial: boolean;
  notice: string;
  accepted: boolean;
  accepted_at: string | null;
  outdated: boolean; // they acknowledged an earlier revision, so the panel says why it asks again
}

/** The licence as the engine states it (DESIGN.md §46.7): the fields of `VideoLicence` that are the engine's, not the person's. */
export type VideoEngineLicence = Pick<VideoLicence, "name" | "summary" | "url" | "revision" | "statement" | "noncommercial" | "notice">;

/** `capabilities.video` (DESIGN.md §46.10): whether a clip can be made on this machine (`available`), why not, the licence, and what is on the machine right now. */
export interface VideoCaps {
  available: boolean;
  state: "checking" | "ready" | "unavailable";
  reason: string | null;
  hint: string | null;
  engine: {
    id: string; title: string; model_id: string; variants: string[]; default_variant: string; memory_gb: number; interruptible: boolean; image_to_video: boolean; sound: boolean; notes: string;
    licence: VideoEngineLicence; // what the engine says of its own licence: the words of the file note and of the panel, without the person's acknowledgement (that is `licence` below)
  };
  licence: VideoLicence;
  qualities: { id: string; label: string; available: boolean; reason: string | null }[];
  chaining: { available: boolean; reason: string | null };
  tools: { ffmpeg: boolean; ffprobe: boolean };
  memory: { ok: boolean; message: string | null }; // whether a clip could start for want of free memory right now
  clips_bytes: number; // what the clips take on disk
}

/** The table that says how long a clip takes (DESIGN.md §46.8): (seconds of video, seconds of work) at `reference_pixels` and 24 frames a second, the first point being a run's fixed
 *  cost. `kind` is `measured` for a table taken on the Spark and `stand-in` for the test engine's. */
export interface VideoEstimateTable {
  points: [number, number][];
  reference_pixels: number;
  kind: "measured" | "stand-in";
  source: string; // where the table's numbers are from, in words: "measured on one Spark setup, 2026-11-19/20 (no natten)"
  overhead_s: number;
  buckets: number[]; // the upper edges, in seconds, of the length buckets clips are sorted into: the form's own length choices
  history: ClipTiming[]; // how long the clips made on THIS installation took, newest first (DESIGN.md §46.8, as changed)
}

/** How long one clip that was made here took: what was asked for (the length as asked, the size and the frame rate, which the work depends on) and `took`, seconds from its start to its
 *  end, loading the models included. */
export interface ClipTiming {
  seconds: number;
  width: number;
  height: number;
  fps: number;
  took: number;
}

/** What the video form needs from the page (DESIGN.md §46.10): the limits the server enforces, so the page repeats none of them. */
export interface VideoLimits {
  size: { multiple: number; min: number; max: number; default: [number, number]; presets: { id: string; label: string; width: number; height: number; make_width: number; make_height: number }[] };
  seconds: { min: number; max: number; default: number; choices: number[]; long_from: number; long_note: string };
  fps: number[];
  images: { start: number; end: number };
  sound_chars: number;
  prompt_chars: number;
  estimate: VideoEstimateTable;
  qualities: { default: string; offered: string[] };
}

/** What the music model needs from the page (DESIGN.md §26.3): the limits the server enforces. */
export interface MusicLimits {
  duration: Range & { default: number }; // seconds, an upper bound: the model may end a piece sooner
  tracks: Range; // versions of one description
  steps: Range & { default: number }; // rendering steps
  description_chars: number;
  lyrics_chars: number;
  field_chars: number;
}

/** One music model: who it is, what it can do (so the Music tab shows only the boxes it takes), its own limits, and whether it can run here (DESIGN.md §51.3). */
export interface MusicModelInfo {
  id: string;
  name: string;
  url: string; // its page, for the licence
  licence: string; // one sentence to read before sharing what it makes
  gated: boolean; // its files need a Hugging Face login and acceptance of its terms
  lyrics: boolean; // can sing words; false = instrumental only
  exact_length: boolean; // the track is as long as asked; false = the length is only an upper bound
  compose: boolean; // makes a track in two stages (composing, then rendering); false = rendering steps only
  description: "structured" | "plain"; // how its description is written
  model: string; // the repository or folder it loads from
  duration: Range & { default: number };
  steps: Range & { default: number };
  available: boolean;
  state: string | null;
  reason: string | null;
  hint: string | null;
}

/** Whether music can be made here (at least one model can), and each model's own words; if none can, why (the Music tab explains it). */
export interface MusicAvailability {
  available: boolean;
  state: string | null;
  reason: string | null;
  hint: string | null;
  model: string; // the default model's repository
  default: string; // the id of the model the tab starts on
  models: MusicModelInfo[];
}

/** The preset buttons of the Size control: a machine's bed (§31.12.8). */
export interface VectorPreset {
  id: string;
  name: string;
  width_mm: number;
  height_mm: number;
}

/** What the Vector form needs from the page (§31.12.2): the limits the server enforces, so that the page never hard-codes them. */
export interface VectorLimits {
  colours: Range & { default: number };
  size_mm: Range & { default: [number, number] }; // a side of the sheet, in millimetres
  versions: Range;
  min_feature_mm: Range & { default: number };
  kerf_mm: Range & { default: number };
  bleed_mm: Range & { default: number };
  shape_layer_cap: number; // layers by shape stop here
  kinds: VectorKind[];
  layers_by: VectorLayersBy[];
  arrangements: VectorArrangement[];
  stack_orders: VectorStackOrder[]; // which colour can be the back sheet of a stacked run (§35.4)
  thin_lines: VectorThinLines[]; // the ways to treat a stroke narrower than the smallest feature (§41.3)
  presets: VectorPreset[];
  defaults: { kind: VectorKind; layers_by: VectorLayersBy; arrangement: VectorArrangement; stack_order: VectorStackOrder; thin_lines: VectorThinLines };
  recipe_max_chars: number; // the longest edited recipe the server accepts
  // The PNG size range (the long side, in pixels). The contract's `limits_vector` does not carry it (it is in the route's description, §31.12.7: 16 to
  // 8192), so it is optional here: the page uses it if the server ever sends it and VECTOR_PNG_RANGE (vector.ts) otherwise.
  png_px?: Range & { default?: number };
}

/** Whether Vector can run here and, if not, why and what to do (as `MusicAvailability` does for Music). */
export interface VectorAvailability {
  available: boolean;
  reason: string | null;
  hint: string | null;
}

/** Whether Enlarge can run here and, if not, why and what to do (DESIGN.md §28.3). */
export interface UpscalerStatus {
  available: boolean;
  model: string | null;
  reason: string | null;
  hint: string | null;
  max_enlargement: number;
}

/** One image model as the server lists it (DESIGN.md §52.6): who it is, its licence, the limits the form must keep to, what it can do, and whether it can run here. */
export interface ImageModelInfo {
  id: string;
  name: string;
  default: boolean; // the studio's own model, Qwen-Image 2.1
  source: "built-in" | "shipped" | "yours";
  file: string;
  repo: string;
  model: string; // what the Model filter calls its runs (`run.model_id`)
  licence: string;
  licence_url: string;
  gated: boolean;
  size_gb: number;
  notes: string;
  aspect_ratios: Record<string, [number, number]>;
  default_aspect: string;
  size: Range & { multiple: number; max_pixels: number };
  steps: Range & { default: number };
  guidance: (Range & { default: number }) | null; // null: the model has no guidance setting
  negative_prompt: boolean;
  edit: boolean;
  transparent: boolean;
  available: boolean;
  state: string | null; // the start-up check: pending, running, done or failed
  reason: string | null; // why it cannot run here, in words
  hint: string | null;
}

export interface ImageModelsCaps {
  default: string;
  folder: string; // where the person's own manifests are read from
  models: ImageModelInfo[];
  problems: { file: string; message: string }[]; // manifests that could not be used, each with why
}

export interface Capabilities {
  pipeline: string;
  model: string;
  modes: Mode[];
  supports: { negative_prompt?: boolean; cfg_scale?: boolean; step_progress?: boolean; transparent?: boolean; edit?: boolean; multi_image?: boolean };
  aspect_ratios: Record<string, [number, number]>;
  defaults: {
    mode: ImageMode;
    aspect_ratio: string;
    width: number;
    height: number;
    steps: number;
    seed: number | null;
    num_images: number;
    transparent: boolean;
  };
  limits: {
    prompt_chars: number;
    steps: Range;
    num_images: Range;
    seed: Range;
    cfg_scale: Range;
    size: Range & { multiple: number; max_pixels: number };
    draft: { long_side: number; steps: number }; // what a draft may be: its long side in pixels, and its most steps
    input_images: Range; // how many images one edit may use
    local_edit: { grow: Range & { default: number }; feather: Range & { default: number }; big_edge_divisor: number }; // a local edit's edge, in pixels of the picture edited (DESIGN.md §48); on a TIFF master up to its long side over `big_edge_divisor` (§49.5)
    master: { max_mb: number; max_mp: number }; // how big a TIFF kept as it is may be, in megabytes and megapixels (DESIGN.md §49.4)
    resolutions: number[]; // Edit's 1K / 2K choices (1024, 2048)
    upload_mb: number; // the largest single upload
    edit_warn_units: number; // an edit costing more units than this gets a warning; 0 = never (DESIGN.md §21.4)
    bin_days: number; // how long a deleted run stays in the bin; 0 = there is no bin and Delete is for good (DESIGN.md §30)
    project_name_max: number; // the longest a project's name may be, in characters (DESIGN.md §32.4)
    music: MusicLimits;
    vector: VectorLimits;
    builder: BuilderLimits; // DESIGN.md §37.4
    speech: SpeechLimits; // DESIGN.md §38.9
    video: VideoLimits; // DESIGN.md §46.10
    annotations?: AnnotationLimits; // DESIGN.md §45.7; missing from a server of before 1.26
  };
  music: MusicAvailability;
  /** The image models (DESIGN.md §52.6). Missing from a server of before 1.32, which has the one. */
  image_models?: ImageModelsCaps;
  /** Looks, the Creative director and Story to screen (DESIGN.md §53 to §56). Missing from a server of before 1.32. */
  creative?: CreativeCaps;
  /** Set by the page, never by the server (`capsForModel`, imagemodels.ts): the model these capabilities have been fitted to, when it is not the studio's own, and the server's own capabilities
   *  they were fitted from, so that fitting them again never starts from a copy. */
  chosen_model?: ImageModelInfo;
  base?: Capabilities;
  vector: VectorAvailability;
  builder: BuilderCaps; // the Prompt builder: set up? what is known of Ollama (§37.4)
  speech: SpeechCaps; // the Speech tab: can it work here, and what each engine says (§38.3, §38.9)
  video: VideoCaps; // the Video tab: can it work here, the licence, and what is on the machine (§46.10)
  upscaler: UpscalerStatus;
  /** More like this (§43.6): whether Variations of this picture can be made here, and the reason if not. Missing from a server of before 1.24, which has no More like this. */
  variations?: { from_picture: boolean; reason: string | null };
  /** Tags, notes and search of runs (DESIGN.md §45.7): whether a search is by `words` (the word index) or a `plain` match (a SQLite without FTS5), and whether Suggest can be used here, with the
   *  reason in words when it cannot. Missing from a server of before 1.26. */
  annotations?: { search: "words" | "plain"; suggest: { available: boolean; reason: string | null } };
  queue_cap: number;
  device: WorkerStatus["device"];
}

/** What a person may type about a run, and how much of a search is used (DESIGN.md §45.7): the server's numbers, so the page does not repeat them. */
export interface AnnotationLimits {
  tags_max: number; // tags on one run
  tag_chars: number; // characters in one tag
  notes_chars: number; // characters in a note
  search_chars: number; // characters of a search the server takes
  search_words: number; // distinct words of a search that are used
}

/** One tag in use, with how many runs have it (`GET /api/tags`): what the tag editor's autocomplete offers. */
export interface TagCount {
  tag: string;
  count: number;
}

/** What the Model and Size drop-downs offer for one tab (`GET /api/runs/facets`, DESIGN.md §45.7). `sizes` is empty except on the Images tab. */
export interface Facets {
  models: { value: string; count: number }[];
  sizes: { width: number; height: number; count: number }[];
}

/** How an edit names one of its images: an upload that is waiting, or an image from an earlier run. */
export type InputRef = ({ upload_id: string } | { image_id: string }) & { role?: InputRole };

/** What POST /api/uploads answers (DESIGN.md §21.6). */
export interface UploadResult {
  upload_id: string;
  width: number;
  height: number;
  has_alpha: boolean;
  bytes: number;
  url: string;
  thumb_url: string | null;
  master?: MasterFacts; // only for a TIFF: it is kept as it came, and `url` is its preview (DESIGN.md §49.4)
}

export interface CreateRunBody {
  mode: ImageMode;
  prompt: string;
  input_images?: InputRef[]; // Edit only, in the order the model sees them
  options: {
    width: number | null;
    height: number | null;
    steps: number;
    seed: number | null;
    num_images: number;
    negative_prompt: string | null;
    cfg_scale: number | null;
    transparent: boolean;
    draft?: boolean;
    full?: FullSize;
    resolution?: number; // Edit only
    shape_from?: number; // Edit only, with Size on Auto
    local_edit?: LocalEdit; // Edit only: change only the region the mask (the last image, role `mask`) marks
    image_model?: string; // Generate only: which image model (DESIGN.md §52); absent = the studio's own, Qwen-Image 2.1
    look_id?: string; // a saved look whose words the server adds to the prompt (DESIGN.md §53)
    seed_spread?: boolean; // absent = the spread rule of 1.32 (DESIGN.md §57); false only to repeat a run made before it exactly, with its consecutive seeds
  };
}

/** A music run (DESIGN.md §26.3). No lyrics means an instrumental track: the server sends the [Instrumental] tag. */
export interface CreateMusicBody {
  mode: "music";
  prompt: string; // the finished description
  lyrics?: string;
  options: {
    music_model?: string; // the model's id; absent = the server's default
    duration: number;
    tracks: number;
    steps: number;
    seed: number | null;
    fields: Record<string, string>;
    seed_spread?: boolean; // absent = the spread rule of 1.32 (DESIGN.md §57); false only to repeat a run made before it exactly, with its consecutive seeds
  };
}

/** A Vector run (DESIGN.md §31.12.5): `options` has exactly the keys of the contract's `create_request.options`. `recipe` null means "the server builds it";
 *  a string is the page's edited text. */
export interface CreateVectorBody {
  mode: "vector";
  prompt: string; // the user's idea (the card and the file names use it)
  options: {
    colours: number;
    palette: string[];
    kind: VectorKind;
    width_mm: number;
    height_mm: number;
    layers_by: VectorLayersBy;
    arrangement: VectorArrangement;
    stack_order: VectorStackOrder;
    bleed_mm: number;
    min_feature_mm: number;
    kerf_mm: number;
    steps: number;
    seed: number | null;
    num_images: number;
    recipe: string | null;
    seed_spread?: boolean; // absent = the spread rule of 1.32 (DESIGN.md §57); false only to repeat a run made before it exactly. (Not one of the contract's `create_request` keys: it is sent only for that repeat)
  };
}

/** The body of `POST /api/vector/recipe` and its answer (§31.12.7): the words the studio will send, for the form to show. Pure text. */
export interface VectorRecipeRequest {
  prompt: string;
  kind: VectorKind;
  colours: number;
  palette: string[];
}
export interface VectorRecipe {
  positive: string;
  negative: string;
}

/** A clip (DESIGN.md §46.10). `options` has the keys of the form; `input_images` is the start picture (Image to video), named as an edit's are. */
export interface CreateVideoBody {
  mode: "video";
  prompt: string; // what happens
  input_images?: InputRef[];
  options: {
    mode: "text" | "image";
    quality: string;
    width: number;
    height: number;
    seconds: number;
    fps: number;
    seed: number | null;
    sound: string;
    keep_sound: boolean;
  };
}

export interface RunsPage {
  runs: Run[];
  next_before: string | null;
}

/** First event on every /api/events connection: a consistent starting point for the live updates. */
export interface Hello {
  status: Status;
  runs: RunsPage;
}
