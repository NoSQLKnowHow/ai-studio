// End-to-end: big TIFFs (DESIGN.md §49, criteria 561 to 570), against the real backend with the fake pipeline and a real Chromium: a 16-bit TIFF goes into the tray, the region is marked on its
// preview, and the result is a TIFF in which only the marked part (and its edge) is different from the file that was uploaded, checked by number against the bytes of both files.
import { clearHistory, expect, promptBox, test, useOptions, type Locator, type Page } from "./helpers";
import { pixelsOf, tiff16 } from "./tiff";

const W = 1200; // 1200 x 800: a 3:2 master, big enough for a window (768 pixels) that is smaller than the picture each way
const H = 800;
const original = tiff16(W, H, 7);

type ApiRun = {
  id: string; status: string; options: { local_edit?: { base: number; grow: number; feather: number } };
  inputs: { position: number; role: string; width: number; height: number; master?: { bytes: number; download_url: string } }[];
  images: { id: string; width: number; height: number; url: string; master?: { bytes: number; url: string; download_url: string } }[];
  error: { message: string } | null;
};
const newestRuns = async (page: Page): Promise<ApiRun[]> => ((await (await page.request.get("/api/runs?limit=10")).json()) as { runs: ApiRun[] }).runs;
const finished = async (page: Page): Promise<ApiRun> => {
  await expect.poll(async () => (await newestRuns(page))[0]?.status, { timeout: 30_000 }).toMatch(/done|failed/);
  return (await newestRuns(page))[0];
};
const tiles = (page: Page): Locator => page.locator(".tray-tile");
const dialog = (page: Page): Locator => page.getByRole("dialog", { name: /Mark the part to change/ });
const canvas = (page: Page): Locator => page.getByTestId("mask-canvas");

async function openWithTiff(page: Page) {
  await useOptions(page, { mode: "edit" });
  await page.goto("/");
  await clearHistory(page);
  await page.getByTestId("tray-file-input").setInputFiles([{ name: "hasselblad.tif", mimeType: "image/tiff", buffer: original }]);
  await expect(tiles(page)).toHaveCount(1);
  await expect(page.locator(".tray-progress")).toHaveCount(0, { timeout: 30_000 });
}

/** Mark the middle fifth of the picture with the Rectangle on the real canvas, and press Done. */
async function markSmallMiddle(page: Page) {
  await tiles(page).first().locator('[data-action="mark"]').click();
  await expect(dialog(page)).toBeVisible();
  await expect(dialog(page).locator('[data-note="master"]')).toContainText("TIFF kept as it is");
  await dialog(page).locator('[data-tool="rect"]').click();
  const box = (await canvas(page).boundingBox())!;
  const at = (x: number, y: number) => ({ x: box.x + box.width * x, y: box.y + box.height * y });
  await page.mouse.move(at(0.4, 0.4).x, at(0.4, 0.4).y);
  await page.mouse.down();
  await page.mouse.move(at(0.5, 0.5).x, at(0.5, 0.5).y, { steps: 4 });
  await page.mouse.move(at(0.6, 0.6).x, at(0.6, 0.6).y, { steps: 4 });
  await page.mouse.up();
  await expect(page.getByTestId("mask-status")).toHaveText("about 4% of the picture is marked, in 1 mark.");
  await dialog(page).locator('[data-action="done"]').click();
  await expect(dialog(page)).toHaveCount(0);
}

test("a TIFF goes into the tray as a TIFF kept as it is, and says so", async ({ page }) => {
  await openWithTiff(page);
  const badge = tiles(page).first().locator('[data-master="true"]');
  await expect(badge).toContainText("TIFF");
  await expect(badge).toHaveAttribute("title", /TIFF, kept as it is, 16-bit, 1 MP/);
  await expect(page.locator('[data-note="master"]')).toContainText("kept exactly as it is");
  await expect(page.locator('[data-note="master"]')).toContainText("no colour conversion");
});

test("a local edit of a TIFF makes a TIFF in which only the marked part is different, and the TIFF downloads", async ({ page }) => {
  await openWithTiff(page);
  await markSmallMiddle(page);
  await expect(page.locator('[data-note="master"]')).toContainText("The result will be a TIFF too");
  await promptBox(page).fill("make the middle gold");
  await page.getByRole("button", { name: "Generate", exact: true }).click();
  const run = await finished(page);
  expect(run.status, run.error?.message).toBe("done");
  expect(run.inputs.map((i) => [i.position, i.role])).toEqual([[1, "reference"], [2, "mask"]]);
  expect(run.inputs[0].master?.bytes).toBe(original.length);
  expect(run.images[0]).toMatchObject({ width: W, height: H }); // the master's size, though the model worked on a window
  const image = run.images[0];
  expect(image.master?.bytes).toBe(original.length); // a copy of the file: same layout, same size

  // the card offers the TIFF and says the PNG is a preview
  const card = page.locator("article.run-card", { hasText: "make the middle gold" });
  await expect(card.getByRole("link", { name: "Download TIFF" })).toBeVisible();
  await expect(card.getByRole("link", { name: "Download preview" })).toBeVisible();

  // the TIFF itself, compared by number with the one that was uploaded
  const response = await page.request.get(image.master!.download_url);
  expect(response.status()).toBe(200);
  expect(response.headers()["content-type"]).toBe("image/tiff");
  const result = await response.body();
  expect(result.length).toBe(original.length);
  const pixelBytes = W * H * 6;
  expect(result.subarray(0, 8).equals(original.subarray(0, 8))).toBe(true); // the header
  expect(result.subarray(8 + pixelBytes).equals(original.subarray(8 + pixelBytes))).toBe(true); // every tag, as it was
  const before = pixelsOf(original, W, H);
  const after = pixelsOf(result, W, H);
  let [left, top, right, bottom, changed] = [W, H, 0, 0, 0];
  for (let y = 0; y < H; y++) {
    for (let x = 0; x < W; x++) {
      const i = (y * W + x) * 3;
      if (before[i] !== after[i] || before[i + 1] !== after[i + 1] || before[i + 2] !== after[i + 2]) {
        changed++;
        left = Math.min(left, x); right = Math.max(right, x + 1); top = Math.min(top, y); bottom = Math.max(bottom, y + 1);
      }
    }
  }
  expect(changed).toBeGreaterThan(10_000); // the model's work is in the picture
  const marked = { left: 480, top: 320, right: 720, bottom: 480 }; // the middle fifth, in the master's own pixels
  const reach = 60; // the edge of the change (a few tens of pixels at this size)
  expect(left).toBeGreaterThanOrEqual(marked.left - reach);
  expect(top).toBeGreaterThanOrEqual(marked.top - reach);
  expect(right).toBeLessThanOrEqual(marked.right + reach);
  expect(bottom).toBeLessThanOrEqual(marked.bottom + reach);
  let insideDifferent = 0;
  for (let y = marked.top + 10; y < marked.bottom - 10; y++) {
    for (let x = marked.left + 10; x < marked.right - 10; x++) {
      const i = (y * W + x) * 3;
      if (before[i] !== after[i] || before[i + 1] !== after[i + 1] || before[i + 2] !== after[i + 2]) insideDifferent++;
    }
  }
  expect(insideDifferent / ((marked.right - marked.left - 20) * (marked.bottom - marked.top - 20))).toBeGreaterThan(0.9); // and the inside is the model's

  // the preview is an ordinary PNG the page can show
  const preview = await page.request.get(image.url);
  expect(preview.headers()["content-type"]).toBe("image/png");
});
