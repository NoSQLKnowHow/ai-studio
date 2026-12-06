// What the page says about a picture's TIFF master (DESIGN.md §49.4): the words and the link of Download TIFF, and what the ordinary Download is for such a picture. Pure, so that it is
// tested without a browser. A picture has a `master` only when the server holds a TIFF for it; every other picture is exactly as it was.

import type { MasterFile } from "./types";

/** "612.4 MB": a TIFF is big, so megabytes up to a thousand of them and then gigabytes. */
export function masterSize(bytes: number): string {
  return bytes >= 1_000_000_000 ? `${(bytes / 1_000_000_000).toFixed(2)} GB` : `${(bytes / 1_000_000).toFixed(1)} MB`;
}

/** The button that downloads the TIFF: its label, link and tooltip; null for a picture that has none. */
export function masterDownload(image: { master?: MasterFile }): { label: string; href: string; title: string } | null {
  const master = image.master;
  if (!master) return null;
  return {
    label: "Download TIFF",
    href: master.download_url,
    title: `The TIFF itself, ${masterSize(master.bytes)}: every pixel as it is, with its colour profile and notes. The picture shown here is a smaller preview of it.`,
  };
}

/** What the ordinary Download is for a picture that has a TIFF: the preview the page shows, not the picture. */
export function previewDownloadTitle(image: { master?: MasterFile }): string | undefined {
  return image.master ? "The preview of this picture (a PNG, at most 2048 pixels on its long side). Download the TIFF for the picture itself." : undefined;
}
