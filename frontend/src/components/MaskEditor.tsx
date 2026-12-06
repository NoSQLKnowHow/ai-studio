import * as Dialog from "@radix-ui/react-dialog";
import { useCallback, useEffect, useId, useMemo, useRef, useState, type KeyboardEvent, type PointerEvent, type ReactElement } from "react";
import { useReturnFocus } from "../hooks";
import { encodeMaskPng, loadMaskRegion } from "../maskcanvas";
import {
  BRUSH_DEFAULT, BRUSH_MAX, BRUSH_MIN, DEFAULT_EDGE, EDGES, MOSTLY_ALL, addOp, applyOp, canRedo, canUndo, circleOp, clearAll, coverage, emptyHistory, extendStroke, isMeaningful, markedWords,
  rasterize, rectFromPercent, rectOp, redo, startStroke, undo, workSizeFor, type Edge, type MaskOp, type Tool,
} from "../maskedit";
import type { MaskResult, TrayMask } from "../tray";
import { BrushIcon, CircleIcon, CloseIcon, PlusIcon, RectIcon, RedoIcon, TrashIcon, UndoIcon } from "./icons";

// The mask editor (DESIGN.md §48.5): a dialog in which a person marks the part of a picture that should change. It opens from a tile of the Edit tray ("Mark the part to change") and hands
// back the marks, the region as a PNG file and how soft the edge is. The rules of marking (what each tool covers, undo and redo, the edge for a size) are in maskedit.ts and tested on exact
// pixels; this file is the pointer, the canvas and the words. A picture is marked with a pointer, so a way that needs none is here too: a rectangle from four percentages.

interface Props {
  open: boolean;
  /** "Image 2: sunset.png", for the title. */
  label: string;
  /** The picture to mark on, and its real size (the marks are made as fractions of it). */
  pictureUrl: string | null;
  width: number;
  height: number;
  /** What was marked before, to open it again (with its undo), or null for a new region. */
  initial: TrayMask | null;
  /** The picture is a TIFF kept as it is (DESIGN.md §49): the region is made at a finer size, and the words say what is different. */
  master?: boolean;
  onDone: (result: MaskResult) => void;
  onCancel: () => void;
  /** Stand-ins for the two things that need a browser, so that a test can do without a canvas. */
  encode?: (mask: Uint8Array, width: number, height: number) => Promise<Blob>;
  loadRegion?: (url: string, width: number, height: number) => Promise<Uint8Array>;
}

const TOOLS: ReadonlyArray<{ id: Tool; label: string; key: string; icon: ReactElement }> = [
  { id: "brush", label: "Brush", key: "B", icon: <BrushIcon /> },
  { id: "circle", label: "Circle", key: "C", icon: <CircleIcon /> },
  { id: "rect", label: "Rectangle", key: "R", icon: <RectIcon /> },
];

/** The marks and the picture under them. Its own component so that opening the editor for another picture starts from that picture's marks (it is keyed by the tile). */
function Editor({ label, pictureUrl, width, height, initial, master = false, onDone, onCancel, encode = encodeMaskPng, loadRegion = loadMaskRegion }: Omit<Props, "open">) {
  const work = useMemo(() => workSizeFor(width, height, master), [width, height, master]);
  const [history, setHistory] = useState(initial?.history ?? emptyHistory);
  const [base, setBase] = useState<Uint8Array | null>(initial?.base ?? null);
  const [loading, setLoading] = useState(!!initial?.fromRun && !initial.base);
  const [tool, setTool] = useState<Tool>("brush");
  const [erase, setErase] = useState(false);
  const [radius, setRadius] = useState(BRUSH_DEFAULT);
  const [edge, setEdge] = useState<Edge>(initial?.edge ?? DEFAULT_EDGE);
  const [draft, setDraft] = useState<MaskOp | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [percent, setPercent] = useState({ left: "", top: "", right: "", bottom: "" });
  const canvas = useRef<HTMLCanvasElement>(null);
  const start = useRef<[number, number] | null>(null); // where the pointer went down, while it is down
  const ids = { size: useId(), hint: useId(), left: useId() };

  // A region that came from an earlier run is a picture on the server: read it into marks once, and the person marks over it.
  useEffect(() => {
    if (!loading || !initial?.url) return;
    let alive = true;
    loadRegion(initial.url, work.width, work.height).then(
      (region) => alive && (setBase(region), setLoading(false)),
      () => alive && (setLoading(false), setProblem("The marked region of the earlier edit could not be read. You can mark it again.")),
    );
    return () => { alive = false; };
  }, [loading, initial?.url, loadRegion, work.width, work.height]);

  const committed = useMemo(() => rasterize(history.ops, work.width, work.height, base), [history, base, work]);
  const shown = useMemo(() => {
    if (!draft) return committed;
    const copy = committed.slice();
    applyOp(copy, draft, work.width, work.height);
    return copy;
  }, [committed, draft, work]);
  const share = useMemo(() => coverage(shown), [shown]);

  // paint the region over the picture (red, see-through); a canvas that cannot be had (a test) is simply not painted
  useEffect(() => {
    const context = canvas.current?.getContext("2d");
    if (!context) return;
    const image = context.createImageData(work.width, work.height);
    for (let i = 0; i < shown.length; i++) {
      if (shown[i]) [image.data[i * 4], image.data[i * 4 + 1], image.data[i * 4 + 2], image.data[i * 4 + 3]] = [255, 40, 40, 125];
    }
    context.putImageData(image, 0, 0);
  }, [shown, work]);

  const point = (event: PointerEvent): [number, number] => {
    const rect = event.currentTarget.getBoundingClientRect();
    return [rect.width ? (event.clientX - rect.left) / rect.width : 0, rect.height ? (event.clientY - rect.top) / rect.height : 0];
  };
  const down = (event: PointerEvent<HTMLCanvasElement>) => {
    if (event.pointerType === "mouse" && event.button !== 0) return;
    event.preventDefault();
    event.currentTarget.setPointerCapture?.(event.pointerId);
    const at = point(event);
    start.current = at;
    setProblem(null);
    setDraft(tool === "brush" ? startStroke(at, radius, erase) : null);
  };
  const move = (event: PointerEvent<HTMLCanvasElement>) => {
    const from = start.current;
    if (!from) return;
    const at = point(event);
    if (tool === "brush") setDraft((op) => (op ? extendStroke(op, at, width, height) : op));
    else setDraft(tool === "circle" ? circleOp(from, at, width, height, erase) : rectOp(from, at, erase));
  };
  const up = (event: PointerEvent<HTMLCanvasElement>) => {
    if (!start.current) return;
    event.currentTarget.releasePointerCapture?.(event.pointerId);
    start.current = null;
    // what was dragged becomes one mark, unless it has no size (a click with the Circle or the Rectangle)
    setDraft((op) => {
      if (op && isMeaningful(op, width, height)) setHistory((h) => addOp(h, op));
      return null;
    });
  };
  const cancelDrag = () => {
    start.current = null;
    setDraft(null);
  };

  const addByNumbers = () => {
    const [left, top, right, bottom] = [percent.left, percent.top, percent.right, percent.bottom].map((text) => (text.trim() === "" ? Number.NaN : Number(text)));
    const op = rectFromPercent(left, top, right, bottom, erase);
    if (!op) return setProblem("Give four numbers from 0 to 100 (left, top, right, bottom), with the right above the left and the bottom below the top.");
    setProblem(null);
    setHistory((h) => addOp(h, op));
  };

  const finish = async () => {
    if (busy) return; // (Done is off while nothing is marked, so there is nothing to check here)
    setBusy(true);
    setProblem(null);
    try {
      const blob = await encode(committed, work.width, work.height);
      onDone({ history, base, work, edge, share: coverage(committed), blob });
    } catch (error) {
      setProblem(error instanceof Error ? error.message : "The marked region could not be made into a picture.");
    } finally {
      setBusy(false);
    }
  };

  const keys = (event: KeyboardEvent) => {
    const target = event.target as HTMLElement;
    if (["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName) && !(event.ctrlKey || event.metaKey)) return;
    const key = event.key.toLowerCase();
    if ((event.ctrlKey || event.metaKey) && key === "z") {
      event.preventDefault();
      setHistory((h) => (event.shiftKey ? redo(h) : undo(h)));
    } else if ((event.ctrlKey || event.metaKey) && key === "y") {
      event.preventDefault();
      setHistory(redo);
    } else if (!event.ctrlKey && !event.metaKey && !event.altKey) {
      const chosen = TOOLS.find((t) => t.key.toLowerCase() === key);
      if (chosen) setTool(chosen.id);
      else if (key === "e") setErase((value) => !value);
    }
  };

  const marks = history.ops.filter((op) => !(op.kind === "all" && op.erase)).length;
  const words = loading ? "Reading the region of the earlier edit…" : markedWords(share, marks);
  const nearlyAll = share >= MOSTLY_ALL;
  return (
    <div className="mask-editor" onKeyDown={keys}>
      <p className="mask-help" id={ids.hint}>
        Paint over the part of the picture that should change. <strong>Only that part can change</strong>: everything outside it, and a thin edge around it, stays exactly as it is.
        Then say what it should become in your prompt.
      </p>
      <div className="mask-toolbar" role="toolbar" aria-label="Marking tools">
        {TOOLS.map((t) => (
          <button key={t.id} type="button" className="button small" data-tool={t.id} aria-pressed={tool === t.id} onClick={() => setTool(t.id)} title={`${t.label} (${t.key})`}>
            {t.icon} {t.label}
          </button>
        ))}
        <button type="button" className="button small" data-action="erase" aria-pressed={erase} onClick={() => setErase((value) => !value)} title="Take marks away instead of adding them (E)">
          Erase
        </button>
        <label className="mask-size" htmlFor={ids.size}>
          Brush size
          <input id={ids.size} type="range" min={BRUSH_MIN} max={BRUSH_MAX} step={0.002} value={radius} disabled={tool !== "brush"} onChange={(event) => setRadius(Number(event.target.value))} />
        </label>
        <span className="mask-history">
          <button type="button" className="button small icon-only" data-action="undo" disabled={!canUndo(history)} onClick={() => setHistory(undo)} aria-label="Undo" title="Undo (Ctrl+Z)"><UndoIcon /></button>
          <button type="button" className="button small icon-only" data-action="redo" disabled={!canRedo(history)} onClick={() => setHistory(redo)} aria-label="Redo" title="Redo (Ctrl+Shift+Z)"><RedoIcon /></button>
          <button type="button" className="button small" data-action="clear" disabled={share === 0 && history.ops.length === 0} onClick={() => setHistory(clearAll)} title="Take every mark away (this can be undone)"><TrashIcon /> Clear</button>
        </span>
      </div>
      <div className="mask-frame" style={{ width: `min(100%, calc(60vh * ${width / height}))`, aspectRatio: `${width} / ${height}` }}>
        {pictureUrl && <img src={pictureUrl} alt="" draggable={false} />}
        <canvas ref={canvas} className="mask-canvas" data-testid="mask-canvas" width={work.width} height={work.height} role="img" aria-label={`The picture, ${words}`} aria-describedby={ids.hint}
          onPointerDown={down} onPointerMove={move} onPointerUp={up} onPointerCancel={cancelDrag} />
      </div>
      <p className="mask-status" role="status" aria-live="polite" data-testid="mask-status">{words}</p>
      {master && (
        <p className="mask-note" data-note="master">
          This picture is a TIFF kept as it is, and you are marking on a preview of it. Only the part you mark, and a thin edge around it, is changed in the file, at the file's own detail;
          the rest of the file, its colour profile and its notes are not touched.
        </p>
      )}
      {nearlyAll && <p className="mask-note">Nearly all of the picture is marked: that is the same as an ordinary edit, and it is quicker to send the picture without a region.</p>}
      <fieldset className="mask-edge">
        <legend>Edge of the change</legend>
        {EDGES.map((choice) => (
          <label key={choice.id} title={choice.hint}>
            <input type="radio" name="mask-edge" value={choice.id} checked={edge === choice.id} onChange={() => setEdge(choice.id)} /> {choice.label}
          </label>
        ))}
        <span className="field-hint">{EDGES.find((choice) => choice.id === edge)?.hint}</span>
      </fieldset>
      <details className="mask-numbers">
        <summary>Add a rectangle by numbers</summary>
        <div className="mask-numbers-grid">
          {(["left", "top", "right", "bottom"] as const).map((side, i) => (
            <label key={side}>
              {side[0].toUpperCase() + side.slice(1)} %
              <input id={i === 0 ? ids.left : undefined} type="number" min={0} max={100} inputMode="decimal" value={percent[side]} onChange={(event) => setPercent((p) => ({ ...p, [side]: event.target.value }))} />
            </label>
          ))}
          <button type="button" className="button small" data-action="add-rect" onClick={addByNumbers}><PlusIcon /> Add</button>
        </div>
        <p className="field-hint">From the left and the top of the picture, as a percentage of its width and height. With Erase on, it takes that rectangle away.</p>
      </details>
      {problem && <p className="mask-problem" role="alert">{problem}</p>}
      <div className="confirm-actions">
        <button type="button" className="button" data-action="cancel" onClick={onCancel}>Cancel</button>
        <button type="button" className="button primary" data-action="done" disabled={busy || loading || coverage(committed) === 0} onClick={() => void finish()}>
          {busy ? "Making the region…" : "Done"}
        </button>
      </div>
      <span className="sr-only" data-testid="mask-label">{label}</span>
    </div>
  );
}

/** The dialog around the editor. */
export function MaskEditor(props: Props) {
  const { props: returnFocus } = useReturnFocus();
  const { open, label, onCancel } = props;
  const close = useCallback((next: boolean) => !next && onCancel(), [onCancel]);
  return (
    <Dialog.Root open={open} onOpenChange={close}>
      <Dialog.Portal>
        <Dialog.Overlay className="overlay" />
        <Dialog.Content className="confirm mask-dialog" aria-describedby={undefined} {...returnFocus}>
          <Dialog.Title>Mark the part to change <span className="mask-title-picture">· {label}</span></Dialog.Title>
          <Dialog.Close className="button ghost small icon-only mask-close" aria-label="Close without keeping the region" type="button"><CloseIcon /></Dialog.Close>
          {open && <Editor {...props} />}
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
