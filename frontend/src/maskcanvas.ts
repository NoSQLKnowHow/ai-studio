// The two things the mask editor needs a browser for: making the region into a PNG file, and reading an earlier run's mask picture back into a region. They are kept out of the editor so
// that it can be tested without a canvas (a test hands it stand-ins); a real browser runs these (the Playwright test for local edits).

import { fromRgba, toRgba } from "./maskedit";

/** The region (one byte a pixel, 255 marked) as a PNG file: white where marked, black elsewhere. */
export async function encodeMaskPng(mask: Uint8Array, width: number, height: number): Promise<Blob> {
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  const context = canvas.getContext("2d");
  if (!context) throw new Error("This browser cannot make the mask picture.");
  context.putImageData(new ImageData(toRgba(mask), width, height), 0, 0);
  return new Promise<Blob>((resolve, reject) => canvas.toBlob((blob) => (blob ? resolve(blob) : reject(new Error("The mask picture could not be made."))), "image/png"));
}

/** A mask picture from the server as a region of `width` by `height` pixels (the picture is scaled to that size if it is another, and read as black and white). */
export async function loadMaskRegion(url: string, width: number, height: number): Promise<Uint8Array> {
  const image = new Image();
  image.crossOrigin = "anonymous";
  await new Promise<void>((resolve, reject) => {
    image.onload = () => resolve();
    image.onerror = () => reject(new Error("The mask picture could not be loaded."));
    image.src = url;
  });
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  const context = canvas.getContext("2d", { willReadFrequently: true });
  if (!context) throw new Error("This browser cannot read the mask picture.");
  context.drawImage(image, 0, 0, width, height);
  return fromRgba(context.getImageData(0, 0, width, height).data);
}
