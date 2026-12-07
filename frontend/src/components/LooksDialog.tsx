import * as Dialog from "@radix-ui/react-dialog";
import { useState } from "react";
import { api } from "../api";
import { useReturnFocus } from "../hooks";
import { compose, EMPTY_LOOK, formOf, lookProblems, roomFor, togglePicture, type Look, type LookForm, type LookLimits } from "../looks";

// Looks (DESIGN.md §53, the Consistency studio): the saved ways for pictures to look, opened from Options. A look is a style and a character, a few sentences each, and up to four pictures that
// show it; choosing one adds its words to the prompt of every Generate until it is un-chosen. This dialog lists them, makes, changes and deletes them, and can write the words of a look from
// pictures the person picks (the Prompt builder's vision model looks at them; the answer is put in the boxes to be read, changed and saved: nothing is saved by looking).

/** A picture of the history that a look may be shown with. */
export interface LookPicture {
  id: string;
  thumb_url: string;
  label: string;
}

interface Props {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  looks: readonly Look[];
  limits: LookLimits;
  chosenId: string; // the look in use, "" for none
  onChoose: (id: string) => void;
  onChanged: () => void | Promise<void>; // the list of looks has changed: read it again (a look just made is chosen only after this has finished, or the page would find the look "gone")
  pictures: readonly LookPicture[]; // recent pictures of the history, newest first
  canDescribe: boolean; // the Prompt builder's model is set up
  describeNote: string | null; // why not, when it is not
  thumbOf: (id: string) => string | null; // a picture's thumbnail address, for the looks' own pictures
}

type Editing = { id: string | null; form: LookForm } | null;

export function LooksDialog({ open, onOpenChange, looks, limits, chosenId, onChoose, onChanged, pictures, canDescribe, describeNote, thumbOf }: Props) {
  const { props: returnFocus } = useReturnFocus();
  const [editing, setEditing] = useState<Editing>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState<"saving" | "describing" | null>(null);
  const [asked, setAsked] = useState(false); // Save was pressed once: show what is wrong with the fields

  const close = (next: boolean) => {
    if (!next) {
      setEditing(null);
      setProblem(null);
      setAsked(false);
    }
    onOpenChange(next);
  };
  const begin = (next: Editing) => {
    setEditing(next);
    setProblem(null);
    setAsked(false);
  };

  const form = editing?.form ?? EMPTY_LOOK;
  const fieldProblems = editing ? lookProblems(form, limits) : {};
  const set = (patch: Partial<LookForm>) => editing && setEditing({ ...editing, form: { ...editing.form, ...patch } });

  const save = async () => {
    if (!editing) return;
    setAsked(true);
    if (Object.keys(fieldProblems).length > 0) return;
    setBusy("saving");
    setProblem(null);
    try {
      const saved = editing.id ? await api.updateLook(editing.id, form) : await api.createLook(form);
      await onChanged();
      setEditing(null);
      if (!editing.id) onChoose(saved.id); // a look just made is the one to use (after the list has it: the page un-chooses a look it does not find)
    } catch (error) {
      setProblem((error as Error).message);
    } finally {
      setBusy(null);
    }
  };

  const describe = async () => {
    setBusy("describing");
    setProblem(null);
    try {
      const found = await api.describeLook(form.pictures);
      set({ style: found.style, character: found.character });
    } catch (error) {
      setProblem((error as Error).message);
    } finally {
      setBusy(null);
    }
  };

  const remove = async (look: Look) => {
    setProblem(null);
    try {
      await api.deleteLook(look.id);
      if (chosenId === look.id) onChoose("");
      await onChanged();
    } catch (error) {
      setProblem((error as Error).message);
    }
  };

  return (
    <Dialog.Root open={open} onOpenChange={close}>
      <Dialog.Portal>
        <Dialog.Overlay className="overlay" />
        <Dialog.Content className="confirm looks-dialog" aria-describedby={undefined} {...returnFocus}>
          <Dialog.Title>{editing ? (editing.id ? "Change look" : "New look") : "Looks"}</Dialog.Title>
          {problem && <p className="field-error" role="alert">{problem}</p>}

          {!editing && (
            <>
              <p className="field-hint">A look is how pictures are made (the light, the colour, the mood) and who or what comes back in them. Choosing one adds its words to every picture you generate, so a set of pictures belongs together.</p>
              {looks.length === 0 ? <p className="field-hint" data-testid="no-looks">You have no looks yet.</p> : (
                <ul className="look-list" aria-label="Your looks">
                  {looks.map((look) => (
                    <li key={look.id} className="look-row" data-look={look.id}>
                      <div className="look-pictures" aria-hidden="true">
                        {look.pictures.map((id) => thumbOf(id)).filter((url): url is string => url !== null).slice(0, 4).map((url) => <img key={url} src={url} alt="" />)}
                      </div>
                      <div className="look-text">
                        <strong>{look.name}</strong>
                        <span className="field-hint">{compose("", look) || "(no words)"}</span>
                      </div>
                      <div className="look-actions">
                        <button type="button" className="button small" aria-pressed={chosenId === look.id} onClick={() => onChoose(chosenId === look.id ? "" : look.id)}>{chosenId === look.id ? "In use" : "Use"}</button>
                        <button type="button" className="button small ghost" onClick={() => begin({ id: look.id, form: formOf(look) })} aria-label={`Change ${look.name}`}>Change</button>
                        <button type="button" className="button small ghost" onClick={() => void remove(look)} aria-label={`Delete ${look.name}`}>Delete</button>
                      </div>
                    </li>
                  ))}
                </ul>
              )}
              <div className="confirm-actions">
                <button type="button" className="button primary" disabled={looks.length >= limits.max} onClick={() => begin({ id: null, form: EMPTY_LOOK })}>New look</button>
                {looks.length >= limits.max && <span className="field-hint">You have {limits.max} looks, which is as many as the studio keeps.</span>}
                <Dialog.Close className="button">Done</Dialog.Close>
              </div>
            </>
          )}

          {editing && (
            <form className="look-form" onSubmit={(event) => { event.preventDefault(); void save(); }}>
              <div className="field">
                <label htmlFor="look-name">Name</label>
                <input id="look-name" value={form.name} maxLength={limits.name_chars + 20} onChange={(e) => set({ name: e.target.value })} autoFocus />
                {asked && fieldProblems.name && <p className="field-error" role="alert">{fieldProblems.name}</p>}
              </div>
              <div className="field">
                <label htmlFor="look-style">Style: how the pictures are made</label>
                <textarea id="look-style" rows={3} value={form.style} placeholder="Soft natural light, muted colours, film grain, a little haze." onChange={(e) => set({ style: e.target.value })} />
                {(asked || form.style.length > limits.text_chars) && fieldProblems.style && <p className="field-error" role="alert">{fieldProblems.style}</p>}
              </div>
              <div className="field">
                <label htmlFor="look-character">Character: who or what comes back</label>
                <textarea id="look-character" rows={3} value={form.character} placeholder="A woman in her thirties with short red hair, a green wool coat and a scar over her left eyebrow." onChange={(e) => set({ character: e.target.value })} />
                {(asked || form.character.length > limits.text_chars) && fieldProblems.character && <p className="field-error" role="alert">{fieldProblems.character}</p>}
              </div>
              <fieldset className="field">
                <legend>Pictures that show it ({form.pictures.length} of {limits.pictures})</legend>
                {pictures.length === 0 ? <p className="field-hint">Make some pictures first: they are what a look is shown with and described from.</p> : (
                  <div className="look-picker" role="group" aria-label="Pictures of your history">
                    {pictures.map((picture) => {
                      const chosen = form.pictures.includes(picture.id);
                      return (
                        <button key={picture.id} type="button" className="look-pick" aria-pressed={chosen} disabled={!chosen && roomFor(form, limits) === 0} title={picture.label}
                          onClick={() => set(togglePicture(form, picture.id, limits))}>
                          <img src={picture.thumb_url} alt={picture.label} />
                        </button>
                      );
                    })}
                  </div>
                )}
                <button type="button" className="button small" disabled={!canDescribe || form.pictures.length === 0 || busy !== null} onClick={() => void describe()}
                  title={canDescribe ? "The Prompt builder's vision model looks at the pictures and writes the style and the character; you read them and change what you like." : (describeNote ?? "The Prompt builder is not set up.")}>
                  {busy === "describing" ? "Looking…" : "Describe from these pictures"}
                </button>
                {!canDescribe && describeNote && <p className="field-hint">{describeNote}</p>}
              </fieldset>
              <p className="field-hint" data-testid="look-adds">It adds to a prompt: <em>{compose("", form) || "(nothing yet)"}</em></p>
              <div className="confirm-actions">
                <button type="submit" className="button primary" disabled={busy !== null}>{busy === "saving" ? "Saving…" : "Save"}</button>
                <button type="button" className="button" onClick={() => begin(null)}>Cancel</button>
              </div>
            </form>
          )}
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
