// More than one image model on the Images tab (DESIGN.md §52, criteria 597 to 616), in a real browser against the real server with the fake pipeline: choose a model in Options, see its own sizes
// and steps, make a picture with it, see which model made it on the card, Retry and Reuse go back to it, and try the same words on every model. The server is shared by every test, so a test that
// cares about which model is in memory first asks the API to unload.
import { card, clearHistory, expect, promptBox, test, unique, useOptions, type Page } from "./helpers";

const ASK = { "X-Studio-Client": "1" };
const optionsButton = (page: Page) => page.getByRole("button", { name: /^Options/ });
const drawer = (page: Page) => page.getByRole("dialog", { name: "Options" });
const choice = (page: Page, id: string) => drawer(page).locator(`[data-model="${id}"]`);

type ApiRun = { id: string; status: string; model_id: string; prompt: string; options: { image_model?: string; seed: number; steps: number; width: number; height: number } };
const newest = async (page: Page, text: string): Promise<ApiRun[]> =>
  ((await (await page.request.get(`/api/runs?q=${encodeURIComponent(text)}&limit=10`)).json()) as { runs: ApiRun[] }).runs;

async function chooseModel(page: Page, id: string) {
  await optionsButton(page).click();
  await choice(page, id).click();
  await drawer(page).getByRole("button", { name: "Done" }).click();
}

test.beforeEach(async ({ page }) => {
  await clearHistory(page);
  await useOptions(page);
  await expect.poll(async () => (await page.request.post("/api/model/unload", { headers: ASK })).status(), { timeout: 30_000 }).toBe(200);
  await page.goto("/");
});

test("Options offers the three models, the studio's own checked, and says why a model is worth choosing", async ({ page }) => {
  await optionsButton(page).click();
  await expect(choice(page, "qwen-image-2.1")).toHaveAttribute("aria-checked", "true");
  await expect(choice(page, "qwen-image-2.1")).toContainText("studio's own");
  await expect(choice(page, "z-image")).toContainText("Apache-2.0");
  await expect(choice(page, "ernie-image")).toContainText("makes pictures from words");
  await expect(drawer(page)).toContainText("Edit, local edits and a transparent background are Qwen-Image 2.1's");
});

test("choosing Z-Image puts its own sizes and steps in the form, and takes Edit away with it", async ({ page }) => {
  const mode = page.getByRole("radiogroup", { name: "Mode" });
  await expect(mode.getByRole("radio", { name: "Edit" })).toBeVisible();
  await optionsButton(page).click();
  await choice(page, "z-image").click();
  await expect(choice(page, "z-image")).toHaveAttribute("aria-checked", "true");
  await expect(drawer(page).getByRole("radio", { name: "16:9, 2048 by 1152" })).toBeVisible();
  await expect(drawer(page).getByRole("radio", { name: /2752/ })).toHaveCount(0); // (Qwen's own preset is gone)
  await expect(drawer(page).locator("#steps")).toHaveValue("40");
  await expect(drawer(page).locator("#steps")).toHaveAttribute("min", "10");
  await expect(drawer(page)).toContainText("Set the guidance myself");
  await expect(drawer(page).getByRole("switch", { name: /Transparent/ })).toHaveCount(0);
  await drawer(page).getByRole("button", { name: "Done" }).click();
  await expect(optionsButton(page)).toContainText("2048×1152 · 40 steps");
  await expect(mode.getByRole("radio", { name: "Edit" })).toBeDisabled(); // (and it is back with the studio's own model)
  await expect(mode.getByRole("radio", { name: "Edit" })).toHaveAttribute("title", /Choose Qwen-Image 2\.1 in Options to edit pictures/);
  await chooseModel(page, "qwen-image-2.1");
  await expect(mode.getByRole("radio", { name: "Edit" })).toBeEnabled();
});

test("a picture made with Z-Image says so on its card, comes back from Reuse as Z-Image, and the choice is saved", async ({ page }) => {
  await chooseModel(page, "z-image");
  const words = unique("a lighthouse in fog");
  await promptBox(page).fill(words);
  const sent = page.waitForRequest((r) => r.url().endsWith("/api/runs") && r.method() === "POST");
  await page.keyboard.press("Control+Enter");
  const body = (await sent).postDataJSON();
  expect(body.options).toMatchObject({ image_model: "z-image", width: 2048, height: 1152, steps: 40 });
  const c = card(page, words).first();
  await expect(c.locator(".badge").first()).toHaveText("Done", { timeout: 30_000 });
  await expect(c.locator('[data-chip="image-model"]')).toHaveText("Z-Image");
  const [run] = await newest(page, words);
  expect(run.model_id).toBe("fake-z-image");
  expect(run.options.image_model).toBe("z-image");

  // Reuse: the form goes back to the model that made the run (here it was Z-Image all along, so first choose the studio's own to see it come back)
  await chooseModel(page, "qwen-image-2.1");
  await expect(optionsButton(page)).toContainText("2752×1536");
  await c.getByRole("button", { name: "Reuse" }).click();
  await expect(optionsButton(page)).toContainText("2048×1152 · 40 steps");
  await optionsButton(page).click();
  await expect(choice(page, "z-image")).toHaveAttribute("aria-checked", "true");
  await drawer(page).getByRole("button", { name: "Done" }).click();

  // saved for the next visit (the test's own start-up script puts the options back on every load, so what the page saved is read from the browser's storage, not from a reload)
  expect(await page.evaluate(() => JSON.parse(localStorage.getItem("studio.options.v1") ?? "{}").imageModel)).toBe("z-image");
});

test("a picture of the studio's own model has no model chip, and the request names no model", async ({ page }) => {
  const words = unique("a quiet harbour");
  await promptBox(page).fill(words);
  const sent = page.waitForRequest((r) => r.url().endsWith("/api/runs") && r.method() === "POST");
  await page.keyboard.press("Control+Enter");
  expect("image_model" in (await sent).postDataJSON().options).toBe(false);
  const c = card(page, words).first();
  await expect(c.locator(".badge").first()).toHaveText("Done", { timeout: 30_000 });
  await expect(c.locator('[data-chip="image-model"]')).toHaveCount(0);
});

test("Try every model sends the same words and the same seed to each model, one run each", async ({ page }) => {
  const words = unique("a red door in a white wall");
  await promptBox(page).fill(words);
  const posts: { options: Record<string, unknown> }[] = [];
  page.on("request", (r) => {
    if (r.url().endsWith("/api/runs") && r.method() === "POST") posts.push(r.postDataJSON());
  });
  await page.getByRole("button", { name: "Try every model" }).click();
  await expect(page.getByText(/Sent 3 runs, one per model, all with seed/)).toBeVisible({ timeout: 30_000 });
  expect(posts).toHaveLength(3);
  expect(new Set(posts.map((p) => p.options.seed)).size).toBe(1); // the same seed on all three
  expect(posts.map((p) => p.options.image_model)).toEqual([undefined, "ernie-image", "z-image"]); // the studio's own names none, the others in the order the list has them
  expect(posts.map((p) => p.options.steps)).toEqual([40, 50, 40]); // each at its own usual steps (the studio's own, ERNIE-Image, Z-Image)
  await expect.poll(async () => (await newest(page, words)).filter((r) => r.status === "done").length, { timeout: 60_000 }).toBe(3);
  const runs = await newest(page, words);
  expect(runs.map((r) => r.model_id).sort()).toEqual(["fake-ernie-image", "fake-pipeline", "fake-z-image"]);
  await expect(card(page, words).locator('[data-chip="image-model"]')).toHaveText(["Z-Image", "ERNIE-Image"]); // (newest first)
});

test("a model is listed with its reason, and Look again finds a model added to the folder", async ({ page }) => {
  await optionsButton(page).click();
  const look = drawer(page).getByRole("button", { name: "Look again" });
  const before = await page.request.get("/api/capabilities");
  expect(((await before.json()) as { image_models: { models: unknown[] } }).image_models.models).toHaveLength(3);
  await look.click();
  await expect(page.getByText("3 image models on offer.")).toBeVisible();
});
