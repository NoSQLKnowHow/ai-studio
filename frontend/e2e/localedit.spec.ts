// End-to-end: local edits (DESIGN.md §48, criteria 513 to 530), against the real backend with the fake pipeline and a real Chromium: the mask editor with a real mouse and a real canvas, the
// region as a PNG file, the request, and the saved picture compared pixel by pixel with the original.
import { clearHistory, expect, promptBox, test, useOptions, type Locator, type Page } from "./helpers";
import { RED, noisePng, png } from "./png";

type Pic = { name: string; mimeType: string; buffer: Buffer };
const noise = (name = "noise.png", width = 300, height = 200): Pic => ({ name, mimeType: "image/png", buffer: noisePng(width, height) });
const flat = (name: string, width: number, height: number): Pic => ({ name, mimeType: "image/png", buffer: png(width, height, RED) });

type ApiRun = {
  id: string; status: string; prompt: string; options: Record<string, unknown> & { local_edit?: { base: number; grow: number; feather: number } };
  inputs: { position: number; id: string; width: number; height: number; role: string; url: string }[];
  images: { id: string; width: number; height: number; url: string }[];
  error: { message: string } | null;
};
const newestRuns = async (page: Page): Promise<ApiRun[]> => ((await (await page.request.get("/api/runs?limit=10")).json()) as { runs: ApiRun[] }).runs;
const finished = async (page: Page): Promise<ApiRun> => {
  await expect.poll(async () => (await newestRuns(page))[0]?.status, { timeout: 30_000 }).toMatch(/done|failed/);
  return (await newestRuns(page))[0];
};

const tiles = (page: Page): Locator => page.locator(".tray-tile");
const markButton = (page: Page, n = 1): Locator => tiles(page).nth(n - 1).locator('[data-action="mark"]');
const dialog = (page: Page): Locator => page.getByRole("dialog", { name: /Mark the part to change/ });
const canvas = (page: Page): Locator => page.getByTestId("mask-canvas");
const status = (page: Page): Locator => page.getByTestId("mask-status");

async function openEdit(page: Page, pictures: Pic[]) {
  await useOptions(page, { mode: "edit" });
  await page.goto("/");
  await clearHistory(page);
  await page.getByTestId("tray-file-input").setInputFiles(pictures);
  await expect(tiles(page)).toHaveCount(pictures.length);
  await expect(page.locator(".tray-progress")).toHaveCount(0, { timeout: 20_000 });
}

/** Drag the mouse across the canvas, from one place to another, given as fractions of the picture. */
async function dragOn(page: Page, from: [number, number], to: [number, number]) {
  const box = (await canvas(page).boundingBox())!;
  const at = ([x, y]: [number, number]) => ({ x: box.x + box.width * x, y: box.y + box.height * y });
  await page.mouse.move(at(from).x, at(from).y);
  await page.mouse.down();
  await page.mouse.move((at(from).x + at(to).x) / 2, (at(from).y + at(to).y) / 2, { steps: 4 });
  await page.mouse.move(at(to).x, at(to).y, { steps: 4 });
  await page.mouse.up();
}

/** Open the editor on a tile, mark the middle of the picture with the Rectangle, and press Done. */
async function markMiddle(page: Page, n = 1) {
  await markButton(page, n).click();
  await expect(dialog(page)).toBeVisible();
  await dialog(page).locator('[data-tool="rect"]').click();
  await dragOn(page, [0.25, 0.25], [0.75, 0.75]);
  await expect(status(page)).toHaveText("about 25% of the picture is marked, in 1 mark.");
  await dialog(page).locator('[data-action="done"]').click();
  await expect(dialog(page)).toHaveCount(0);
}

/** Compare two pictures of the server in the page: how many pixels differ outside a box (widened by `margin`) and how many inside a smaller box. */
async function compare(page: Page, originalUrl: string, resultUrl: string, box: { left: number; top: number; right: number; bottom: number }, margin: number, inner: number) {
  return page.evaluate(async ({ a, b, box, margin, inner }) => {
    const read = async (url: string) => {
      const bitmap = await createImageBitmap(await (await fetch(url)).blob());
      const canvas = new OffscreenCanvas(bitmap.width, bitmap.height);
      const context = canvas.getContext("2d")!;
      context.drawImage(bitmap, 0, 0);
      return { width: bitmap.width, height: bitmap.height, data: context.getImageData(0, 0, bitmap.width, bitmap.height).data };
    };
    const [original, result] = await Promise.all([read(a), read(b)]);
    if (original.width !== result.width || original.height !== result.height) return { sameSize: false, outside: -1, outsideDifferent: -1, inside: -1, insideDifferent: -1 };
    let outside = 0, outsideDifferent = 0, inside = 0, insideDifferent = 0;
    for (let y = 0; y < original.height; y++) {
      for (let x = 0; x < original.width; x++) {
        const i = (y * original.width + x) * 4;
        const same = original.data[i] === result.data[i] && original.data[i + 1] === result.data[i + 1] && original.data[i + 2] === result.data[i + 2];
        const near = x >= box.left - margin && x < box.right + margin && y >= box.top - margin && y < box.bottom + margin;
        const core = x >= box.left + inner && x < box.right - inner && y >= box.top + inner && y < box.bottom - inner;
        if (!near) { outside++; if (!same) outsideDifferent++; }
        if (core) { inside++; if (!same) insideDifferent++; }
      }
    }
    return { sameSize: true, outside, outsideDifferent, inside, insideDifferent };
  }, { a: originalUrl, b: resultUrl, box, margin, inner });
}

// ------------------------------------------------------------------ marking and sending
test("a region marked with the mouse is the only part of the saved picture that changes", async ({ page }) => {
  await openEdit(page, [noise()]);
  await markMiddle(page);
  await expect(tiles(page).first().locator(".tray-region")).toContainText("Region");
  await expect(page.getByText(/Only the marked part of image 1 will change/)).toBeVisible();
  await expect(page.getByLabel(/Result follows image/)).toHaveCount(0); // a local edit keeps its picture's own shape: the selector is gone

  await promptBox(page).fill("make the middle gold");
  await page.getByRole("button", { name: "Generate", exact: true }).click();
  const run = await finished(page);
  expect(run.status, run.error?.message).toBe("done");
  expect(run.options.local_edit).toEqual({ base: 1, grow: 2, feather: 4 }); // Soft, for a picture 300 pixels on its long side: the server's 8 and 12 at 1024, scaled
  expect(run.inputs.map((i) => [i.position, i.role])).toEqual([[1, "reference"], [2, "mask"]]); // the mask is the last image
  expect(run.images[0]).toMatchObject({ width: 300, height: 200 }); // the original's size, though the model worked at its own

  const box = { left: 75, top: 50, right: 225, bottom: 150 }; // the marked rectangle, in the picture's own pixels
  const result = await compare(page, run.inputs[0].url, run.images[0].url, box, 20, 12);
  expect(result.sameSize).toBe(true);
  expect(result.outside).toBeGreaterThan(20_000);
  expect(result.outsideDifferent).toBe(0); // not one pixel outside the region and its edge changed
  expect(result.insideDifferent / result.inside).toBeGreaterThan(0.9); // and the inside is the model's
});

test("the card says it was a local edit, and shows the mask among its sources", async ({ page }) => {
  await openEdit(page, [noise()]);
  await markMiddle(page);
  await promptBox(page).fill("a local edit for the card");
  await page.getByRole("button", { name: "Generate", exact: true }).click();
  const run = await finished(page);
  expect(run.status).toBe("done");
  const card = page.locator("article.run-card", { hasText: "a local edit for the card" });
  await expect(card).toContainText("2 images");
  await expect(card).toContainText("local edit");
  await expect(card.getByRole("button", { name: "Open the mask, image 2 of 2" })).toBeVisible();
});

test("Reuse brings the region back on its picture, and the editor reads it back from the server's mask", async ({ page }) => {
  await openEdit(page, [noise()]);
  await markMiddle(page);
  await promptBox(page).fill("reuse my region");
  await page.getByRole("button", { name: "Generate", exact: true }).click();
  await finished(page);
  await clearTray(page);
  const card = page.locator("article.run-card", { hasText: "reuse my region" });
  await card.getByRole("button", { name: "Reuse" }).click();
  await expect(tiles(page)).toHaveCount(1);
  await expect(tiles(page).first().locator(".tray-region")).toContainText("Region");
  await markButton(page).click(); // the real canvas reads the real mask file back
  await expect(status(page)).toHaveText("about 25% of the picture is marked, in 0 marks.");
  await dialog(page).locator('[data-tool="rect"]').click();
  await dragOn(page, [0.9, 0.9], [1, 1]); // and marks over it
  await expect(status(page)).toHaveText(/^about 26% of the picture is marked, in 1 mark\.$/);
  await dialog(page).locator('[data-action="cancel"]').click();
});

async function clearTray(page: Page) {
  while ((await tiles(page).count()) > 0) await tiles(page).first().locator('[data-action="remove"]').click();
}

// ------------------------------------------------------------------ the editor
test("a rectangle by numbers marks without a pointer, and Cancel keeps nothing", async ({ page }) => {
  await openEdit(page, [noise()]);
  await markButton(page).click();
  await dialog(page).getByText("Add a rectangle by numbers").click();
  await dialog(page).getByLabel("Left %").fill("10");
  await dialog(page).getByLabel("Top %").fill("10");
  await dialog(page).getByLabel("Right %").fill("60");
  await dialog(page).getByLabel("Bottom %").fill("90");
  await dialog(page).locator('[data-action="add-rect"]').click();
  await expect(status(page)).toHaveText("about 40% of the picture is marked, in 1 mark.");
  await page.keyboard.press("Control+z");
  await expect(status(page)).toHaveText("Nothing is marked yet.");
  await dialog(page).locator('[data-action="add-rect"]').click();
  await dialog(page).locator('[data-action="cancel"]').click();
  await expect(dialog(page)).toHaveCount(0);
  await expect(tiles(page).first().locator(".tray-region")).toHaveCount(0); // nothing was kept
});

test("the circle, the brush, erase and undo work with the mouse on a real canvas", async ({ page }) => {
  await openEdit(page, [noise()]);
  await markButton(page).click();
  await dialog(page).locator('[data-tool="circle"]').click();
  await dragOn(page, [0.5, 0.5], [0.5, 0.75]); // a radius of a quarter of the height: round on the picture
  await expect(status(page)).toHaveText(/^about 1[0-9]% of the picture is marked, in 1 mark\.$/);
  await dialog(page).locator('[data-tool="brush"]').click();
  await dragOn(page, [0.05, 0.1], [0.95, 0.1]);
  await expect(status(page)).toHaveText(/in 2 marks\.$/);
  await dialog(page).locator('[data-action="erase"]').click();
  await dragOn(page, [0.05, 0.1], [0.95, 0.1]);
  await expect(status(page)).toHaveText(/^about 1[0-9]% of the picture is marked, in 3 marks\.$/); // the stroke is gone again
  await dialog(page).locator('[data-action="undo"]').click();
  await dialog(page).locator('[data-action="undo"]').click();
  await dialog(page).locator('[data-action="undo"]').click();
  await expect(status(page)).toHaveText("Nothing is marked yet.");
  await expect(dialog(page).locator('[data-action="done"]')).toBeDisabled();
});

test("an edit has one region: another picture's button says so, and taking the region off frees it", async ({ page }) => {
  await openEdit(page, [noise("a.png"), flat("b.png", 240, 240)]);
  await markMiddle(page, 1);
  await expect(markButton(page, 2)).toBeDisabled();
  await expect(markButton(page, 2)).toHaveAttribute("title", /one marked region, and it is on another picture/);
  await tiles(page).first().locator('[data-action="unmark"]').click();
  await expect(tiles(page).first().locator(".tray-region")).toHaveCount(0);
  await expect(markButton(page, 2)).toBeEnabled();
});

test("the mask counts as one of the images: four pictures and a region are too many", async ({ page }) => {
  await openEdit(page, [noise("a.png"), flat("b.png", 100, 100), flat("c.png", 100, 100), flat("d.png", 100, 100)]);
  await markMiddle(page, 1);
  await promptBox(page).fill("too many");
  await expect(page.getByRole("button", { name: "Generate", exact: true })).toBeDisabled();
  await expect(page.getByText(/at most 4 images and the mask counts as one/)).toBeVisible();
  await tiles(page).nth(3).locator('[data-action="remove"]').click();
  await expect(page.getByRole("button", { name: "Generate", exact: true })).toBeEnabled();
});

test("on a phone the editor fits the screen and its buttons can be reached", async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 740 });
  await openEdit(page, [noise()]);
  await markButton(page).click();
  const panel = await dialog(page).boundingBox();
  expect(panel!.x).toBeGreaterThanOrEqual(0);
  expect(panel!.x + panel!.width).toBeLessThanOrEqual(360);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await dragOn(page, [0.2, 0.2], [0.8, 0.8]);
  await expect(status(page)).toHaveText(/of the picture is marked, in 1 mark\.$/);
  await dialog(page).locator('[data-action="done"]').scrollIntoViewIfNeeded();
  await expect(dialog(page).locator('[data-action="done"]')).toBeVisible();
});

// ------------------------------------------------------------------ what the server refuses reaches the person
test("a mask of another shape sent by hand is refused in words at its field, and nothing is queued", async ({ page }) => {
  await openEdit(page, [noise()]);
  const upload = async (buffer: Buffer) => (await (await page.request.post("/api/uploads", { data: buffer, headers: { "X-Studio-Client": "1" } })).json()) as { upload_id: string };
  const picture = await upload(noisePng(300, 200));
  const wrongShape = await upload(png(100, 100, [255, 255, 255]));
  const response = await page.request.post("/api/runs", {
    headers: { "X-Studio-Client": "1" },
    data: { mode: "edit", prompt: "x", input_images: [{ upload_id: picture.upload_id }, { upload_id: wrongShape.upload_id, role: "mask" }], options: { steps: 3, local_edit: { base: 1 } } },
  });
  expect(response.status()).toBe(422);
  expect(JSON.stringify(await response.json())).toContain("not the same shape");
  expect((await newestRuns(page)).length).toBe(0);
});
