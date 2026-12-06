// Three music models on one tab (DESIGN.md §51, criteria 576 to 592), in a real browser against the real server with the fake music pipeline: choose a model, see its own boxes, make a track with it,
// try the same description on every model, and Reuse a track on the model that made it. The server is shared by every test, so a test that cares about the model first asks the API to unload.
import { clearHistory, expect, test, unique, useOptions, type Locator, type Page } from "./helpers";

const ASK = { "X-Studio-Client": "1" };
const musicTab = (page: Page) => page.getByRole("tab", { name: "Music" });
const form = (page: Page) => page.getByRole("region", { name: "New music" });
const make = (page: Page) => page.getByRole("button", { name: "Make music", exact: true });
const lyricsBox = (page: Page) => form(page).getByRole("textbox", { name: "Lyrics" });
const every = (page: Page) => page.getByRole("button", { name: "Try on every model", exact: true });
const choice = (page: Page, id: string) => form(page).locator(`[data-model="${id}"]`);
const trackCards = (page: Page, text: string): Locator => page.locator("article.music-card", { hasText: text });
const done = (c: Locator) => expect(c.locator(".badge").first()).toHaveText("Done", { timeout: 30_000 });

type ApiRun = { id: string; status: string; options: { music_model?: string; seed: number; steps: number; duration: number }; prompt: string; model_id: string };
const newest = async (page: Page, n: number): Promise<ApiRun[]> => ((await (await page.request.get(`/api/runs?kind=music&limit=${n}`)).json()) as { runs: ApiRun[] }).runs;

async function openMusic(page: Page) {
  await page.goto("/");
  await musicTab(page).click();
  await expect(form(page)).toBeVisible();
}

test.beforeEach(async ({ page }) => {
  await clearHistory(page);
  await useOptions(page);
  await expect.poll(async () => (await page.request.post("/api/model/unload", { headers: ASK })).status(), { timeout: 30_000 }).toBe(200);
});

test("the tab offers the three models, starts on MiniMax-Music3 and says what each is", async ({ page }) => {
  await openMusic(page);
  await expect(choice(page, "minimax-music3")).toHaveAttribute("aria-checked", "true");
  await expect(choice(page, "stable-audio-3")).toHaveText("Stable Audio 3.0");
  await expect(choice(page, "ace-step")).toHaveText("ACE-Step 1.5");
  await expect(page.getByTestId("music-model-about")).toContainText("it may end a piece sooner");
  await choice(page, "stable-audio-3").click();
  await expect(page.getByTestId("music-model-about")).toContainText("Makes exactly the length you ask for");
  await expect(page.getByTestId("music-licence")).toContainText("Stable Audio 3.0");
  await expect(page.getByTestId("music-licence")).toContainText("HF_TOKEN");
});

test("a model that cannot sing has no lyrics box, and the one that can brings it back as it was", async ({ page }) => {
  await openMusic(page);
  await page.getByRole("switch", { name: "Add lyrics" }).check();
  await lyricsBox(page).fill("[Verse]\nla la");
  await choice(page, "stable-audio-3").click();
  await expect(page.getByRole("switch", { name: "Add lyrics" })).toHaveCount(0);
  await expect(lyricsBox(page)).toHaveCount(0);
  await expect(form(page)).toContainText("Stable Audio 3.0 makes instrumental music only");
  await choice(page, "ace-step").click();
  await expect(lyricsBox(page)).toHaveValue("[Verse]\nla la");
});

test("a track made with Stable Audio 3.0 says so on its card, in its own style and steps, and sends no lyrics", async ({ page }) => {
  await openMusic(page);
  await choice(page, "stable-audio-3").click();
  const genre = unique("synthpop");
  await form(page).getByLabel("Genre").fill(genre);
  await form(page).getByLabel("Tempo (BPM)").fill("120");
  await expect(form(page).getByLabel("Description sent to the model")).toHaveValue(`${genre}, instrumental, 120 BPM`);
  const sent = page.waitForRequest((r) => r.url().endsWith("/api/runs") && r.method() === "POST");
  await make(page).click();
  const body = (await sent).postDataJSON();
  expect(body.options).toMatchObject({ music_model: "stable-audio-3", steps: 8, duration: 60 });
  expect("lyrics" in body).toBe(false);
  const card = trackCards(page, genre).first();
  await done(card);
  await expect(card.locator(".run-meta")).toContainText("Stable Audio 3.0 · 1 min · 8 steps");
  await expect(card.locator(".run-meta")).not.toContainText("up to");
  await expect(card.locator("audio")).toHaveCount(1);
});

test("Try on every model makes one track on each model, the same words and the same seed, one after another", async ({ page }) => {
  await openMusic(page);
  const genre = unique("ambient");
  await form(page).getByLabel("Genre").fill(genre);
  await every(page).click();
  const cards = trackCards(page, genre);
  await expect(cards).toHaveCount(3);
  for (const index of [0, 1, 2]) await done(cards.nth(index));
  const runs = (await newest(page, 3)).reverse(); // oldest first: the order they were sent in
  expect(runs.map((run) => run.options.music_model)).toEqual(["minimax-music3", "stable-audio-3", "ace-step"]);
  expect(new Set(runs.map((run) => run.options.seed)).size).toBe(1);
  expect(runs.map((run) => run.options.steps)).toEqual([30, 8, 8]);
  expect(runs.every((run) => run.options.duration === 60)).toBe(true);
  expect(runs[0].prompt).toContain("Global Metadata");
  expect(runs[1].prompt).toBe(`${genre}, instrumental`);
  expect(runs.map((run) => run.model_id)).toEqual(["fake-music", "fake-stable-audio-3", "fake-ace-step"]);
  // the three cards name their model
  const text = await cards.allTextContents();
  for (const name of ["MiniMax-Music3", "Stable Audio 3.0", "ACE-Step 1.5"]) expect(text.some((t) => t.includes(name))).toBe(true);
  await expect(page.locator(".toast, [role=status]").filter({ hasText: "Started 3 tracks to compare" }).first()).toBeVisible();
});

test("with lyrics, Try on every model leaves out the model that cannot sing, and says so", async ({ page }) => {
  await openMusic(page);
  const genre = unique("folk");
  await form(page).getByLabel("Genre").fill(genre);
  await page.getByRole("switch", { name: "Add lyrics" }).check();
  await lyricsBox(page).fill("[Verse]\nla la");
  await every(page).click();
  await expect(trackCards(page, genre)).toHaveCount(2);
  await expect(page.locator("[role=status]").filter({ hasText: "Stable Audio 3.0 makes instrumental music only" }).first()).toBeVisible();
  const runs = await newest(page, 2);
  expect(runs.map((run) => run.options.music_model).sort()).toEqual(["ace-step", "minimax-music3"]);
});

test("Reuse brings back the model that made the track", async ({ page }) => {
  await openMusic(page);
  await choice(page, "ace-step").click();
  const genre = unique("jazz");
  await form(page).getByLabel("Genre").fill(genre);
  await make(page).click();
  const card = trackCards(page, genre).first();
  await done(card);
  await choice(page, "minimax-music3").click(); // away, then back by Reuse
  await form(page).getByLabel("Genre").fill("something else");
  await card.getByRole("button", { name: "Reuse" }).click();
  await expect(choice(page, "ace-step")).toHaveAttribute("aria-checked", "true");
  await expect(form(page).getByLabel("Genre")).toHaveValue(genre);
});

test("the choice of model is remembered across a reload", async ({ page }) => {
  await openMusic(page);
  await choice(page, "stable-audio-3").click();
  await page.reload();
  await musicTab(page).click();
  await expect(choice(page, "stable-audio-3")).toHaveAttribute("aria-checked", "true");
});

test("a model that cannot run here is shown with its reason and cannot be chosen, while the others work", async ({ page }) => {
  await page.route("**/api/capabilities", async (route) => {
    const response = await route.fetch();
    const body = await response.json();
    body.music.models = body.music.models.map((m: { id: string }) =>
      m.id === "stable-audio-3" ? { ...m, available: false, state: "failed", reason: "The diffusers package is not installed.", hint: "Rebuild the image (docker compose build)." } : m);
    await route.fulfill({ response, json: body });
  });
  await openMusic(page);
  await expect(choice(page, "stable-audio-3")).toBeDisabled();
  await expect(choice(page, "stable-audio-3")).toHaveAttribute("title", /can't run on this server: The diffusers package is not installed\./);
  await expect(choice(page, "minimax-music3")).toBeEnabled();
  await form(page).getByLabel("Genre").fill(unique("calm"));
  await every(page).click();
  await expect(trackCards(page, "calm")).toHaveCount(2); // the two that can run
  await expect(page.locator("[role=status]").filter({ hasText: "Stable Audio 3.0 can't run on this server." }).first()).toBeVisible();
});
