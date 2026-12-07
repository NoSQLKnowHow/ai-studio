import { modelsOf, modelSummary, OWN_MODEL } from "../imagemodels";
import type { Capabilities } from "../types";

// The choice of image model (DESIGN.md §52.6), at the top of the Options drawer. Shown only when there is a choice (a server of before 1.32, or one with a single model, has none). Each model is a
// radio: its name, the one line a person should read before using it (its licence, or why it cannot run here), and its sizes and steps. A model that cannot run is shown, greyed, with the reason
// in the server's words, because a model that is simply missing from the list tells nobody what to fix. The manifests the studio could not read are listed with why, and Look again reads the
// folder again, so that a model that was just added is offered without a restart.

interface Props {
  caps: Capabilities; // fitted to the chosen model (`capsForModel`); the list itself is the server's
  onModel: (id: string) => void;
  onLookAgain: () => void;
  lookingAgain: boolean;
}

export function ImageModelPicker({ caps, onModel, onLookAgain, lookingAgain }: Props) {
  const models = modelsOf(caps);
  if (models.length < 2) return null;
  const listing = (caps.base ?? caps).image_models;
  const chosen = caps.chosen_model?.id ?? OWN_MODEL;
  return (
    <section className="drawer-section" aria-label="Image model" data-section="image-model">
      <h3>Image model</h3>
      <div className="model-picker" role="radiogroup" aria-label="Image model">
        {models.map((model) => {
          const selected = model.default ? chosen === OWN_MODEL : chosen === model.id;
          return (
            <button key={model.id} type="button" role="radio" aria-checked={selected} disabled={!model.available && !selected} className="model-option" data-model={model.id}
              onClick={() => onModel(model.default ? OWN_MODEL : model.id)}>
              <span className="model-name">{model.name}{model.default ? " · studio's own" : ""}</span>
              <span className={model.available ? "model-line" : "model-line model-bad"}>{modelSummary(model)}</span>
              {model.available && (
                <span className="model-line">
                  {model.size.max_pixels >= 1e6 ? `up to ${(model.size.max_pixels / 1e6).toFixed(1)} MP` : "small pictures"} · {model.steps.default} steps · {model.edit ? "makes and edits pictures" : "makes pictures from words"}
                  {model.negative_prompt ? " · negative prompt" : ""}{model.transparent ? " · transparent" : ""}
                </span>
              )}
              {!model.available && model.hint && <span className="model-line model-bad">{model.hint}</span>}
            </button>
          );
        })}
      </div>
      <p className="field-hint">
        Edit, local edits and a transparent background are Qwen-Image 2.1's. The other models make a picture from words, and each has its own sizes and steps: choosing one sets the form to them.
      </p>
      {listing && listing.problems.length > 0 && (
        <ul className="model-problems" role="alert" aria-label="Model files that could not be used">
          {listing.problems.map((problem) => <li key={problem.file} className="field-error">{problem.message}</li>)}
        </ul>
      )}
      <p className="field-hint">
        To add a model, put its manifest in <code>{listing?.folder ?? "the image-models folder"}</code> (<code>scripts/check_image_model.py</code> writes one), then
        {" "}<button type="button" className="link-button" onClick={onLookAgain} disabled={lookingAgain}>{lookingAgain ? "Looking…" : "Look again"}</button>.
      </p>
    </section>
  );
}
