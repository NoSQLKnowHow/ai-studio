import { createContext, useContext } from "react";

// The names of the image models, by id, for the places that name the model of a run (DESIGN.md §52.6): the chip on a card of a run of another model than the studio's own. App fills it from
// `capabilities.image_models`; without it (before the capabilities have arrived, a test that does not care, a model that has since been removed) the chip says the id, which is true.
export type ImageModelNames = Readonly<Record<string, string>>;
export const NO_MODEL_NAMES: ImageModelNames = {};
export const ImageModelNamesContext = createContext<ImageModelNames>(NO_MODEL_NAMES);
export const useImageModelNames = (): ImageModelNames => useContext(ImageModelNamesContext);
