// Looks, the Creative director, Story to screen and the Photo lab (DESIGN.md §53 to §56, criteria 621 to 651), in a real browser against the real server with the fake image pipeline, the
// scripted Prompt builder model (STUDIO_BUILDER_LLM=fake) and a real ffmpeg for the film. The server is shared by every test, so each starts from an empty history and, for the Director, an empty
// list of sessions and looks (those are files in the data folder, so the tests clear them over the API).
import { card, clearHistory, expect, generate, promptBox, test, unique, useOptions, type Page } from "./helpers";
import { RED, png } from "./png";

const ASK = { "X-Studio-Client": "1" };
const optionsButton = (page: Page) => page.getByRole("button", { name: /^Options/ });
const drawer = (page: Page) => page.getByRole("dialog", { name: "Options" });
const looksDialog = (page: Page) => page.getByRole("dialog", { name: /Looks|New look|Change look/ });
const tab = (page: Page, name: string) => page.getByRole("tab", { name, exact: true });

async function clearCreative(page: Page) {
  const looks = ((await (await page.request.get("/api/looks")).json()) as { looks: { id: string }[] }).looks;
  for (const look of looks) await page.request.delete(`/api/looks/${look.id}`, { headers: ASK });
  const sessions = ((await (await page.request.get("/api/director")).json()) as { sessions: { id: string }[] }).sessions;
  for (const session of sessions) await page.request.delete(`/api/director/${session.id}`, { headers: ASK });
  const stories = ((await (await page.request.get("/api/stories")).json()) as { stories: { id: string }[] }).stories;
  for (const story of stories) await page.request.delete(`/api/stories/${story.id}`, { headers: ASK });
}

test.beforeEach(async ({ page }) => {
  await clearHistory(page);
  await clearCreative(page);
  await useOptions(page);
  await page.goto("/");
});

// ---------------------------------------------------------------------------------------------------------------- looks
test("a look is made in Options, is the one in use, and the next picture is made in it and says so", async ({ page }) => {
  await optionsButton(page).click();
  await drawer(page).getByRole("button", { name: "Manage looks…" }).click();
  await expect(looksDialog(page).getByTestId("no-looks")).toBeVisible();
  await looksDialog(page).getByRole("button", { name: "New look" }).click();
  const name = unique("Noir");
  await looksDialog(page).getByLabel("Name").fill(name);
  await looksDialog(page).getByLabel(/^Style/).fill("grainy black and white");
  await looksDialog(page).getByLabel(/^Character/).fill("an old keeper in a yellow coat");
  await expect(looksDialog(page).getByTestId("look-adds")).toHaveText("It adds to a prompt: An old keeper in a yellow coat. Grainy black and white.");
  await looksDialog(page).getByRole("button", { name: "Save" }).click();
  await expect(looksDialog(page).getByRole("button", { name: "In use" })).toBeVisible();
  await looksDialog(page).getByRole("button", { name: "Done" }).click();
  await expect(drawer(page).getByTestId("look-adds-now")).toContainText("Adds to every prompt: An old keeper in a yellow coat. Grainy black and white.");
  await drawer(page).getByRole("button", { name: "Done" }).click();

  const words = unique("a lighthouse at dusk");
  const sent = page.waitForRequest((r) => r.url().endsWith("/api/runs") && r.method() === "POST");
  await promptBox(page).fill(words);
  await page.keyboard.press("Control+Enter");
  expect((await sent).postDataJSON().options.look_id).toMatch(/^[0-9a-f]{32}$/);
  const c = card(page, words).first();
  await expect(c.locator(".badge").first()).toHaveText("Done", { timeout: 30_000 });
  await expect(c.locator('[data-chip="look"]')).toHaveText(`Look: ${name}`);
  const run = ((await (await page.request.get(`/api/runs?q=${encodeURIComponent(words)}`)).json()) as { runs: { effective_prompt: string; prompt: string }[] }).runs[0];
  expect(run.prompt).toBe(words);
  expect(run.effective_prompt).toBe(`${words}. An old keeper in a yellow coat. Grainy black and white.`);
});

test("a look can be described from pictures in the history, read, and saved", async ({ page }) => {
  await generate(page, unique("a red door"));
  await expect(page.locator(".run-card .badge").first()).toHaveText("Done", { timeout: 30_000 });
  await optionsButton(page).click();
  await drawer(page).getByRole("button", { name: "Manage looks…" }).click();
  await looksDialog(page).getByRole("button", { name: "New look" }).click();
  await looksDialog(page).getByLabel("Name").fill(unique("Described"));
  await looksDialog(page).getByRole("group", { name: "Pictures of your history" }).getByRole("button").first().click();
  await looksDialog(page).getByRole("button", { name: "Describe from these pictures" }).click();
  await expect(looksDialog(page).getByLabel(/^Style/)).toHaveValue(/soft natural light, muted colours, film grain \(scripted, 1 picture seen\)/);
  await expect(looksDialog(page).getByLabel(/^Character/)).toHaveValue("a young woman with short red hair in a green coat");
  expect(((await (await page.request.get("/api/looks")).json()) as { looks: unknown[] }).looks).toHaveLength(0); // (looking saved nothing)
  await looksDialog(page).getByRole("button", { name: "Save" }).click();
  await expect(looksDialog(page).getByRole("list", { name: "Your looks" })).toBeVisible();
  expect(((await (await page.request.get("/api/looks")).json()) as { looks: { pictures: string[] }[] }).looks[0].pictures).toHaveLength(1);
});

// ---------------------------------------------------------------------------------------------------------------- the Creative director
test("the Director tab finds the best pictures of an idea, shows what the judge said, and keeps them when asked", async ({ page }) => {
  await expect(page.getByRole("tab")).toHaveText(["Images", "Music", "Vector", "Prompt builder", "Speech", "Video", "Director"]);
  await tab(page, "Director").click();
  const goal = unique("a lighthouse keeper's kitchen");
  await page.getByLabel("What do you want?").fill(goal);
  await page.getByLabel("Directions").selectOption("2");
  await page.getByLabel("Rounds").selectOption("2");
  await page.getByLabel("Show the best").selectOption("2");
  await page.getByRole("button", { name: "Find the picture" }).click();
  const session = page.getByRole("article", { name: /Creative director:/ }).first();
  await expect(session.locator(".badge").first()).toHaveText("Done", { timeout: 90_000 });
  const best = session.getByRole("region", { name: "The best pictures" });
  await expect(best.getByRole("figure")).toHaveCount(2);
  await expect(best.getByText(/\d+ of 10/).first()).toBeVisible();
  await expect(best.getByText(/language model's opinion/)).toBeVisible();
  await expect(session.getByRole("region", { name: "Round 1" }).getByRole("figure")).toHaveCount(2);
  await expect(session.getByRole("region", { name: "Round 2" }).getByRole("figure")).toHaveCount(1);
  // nothing is kept until the button is pressed
  const before = ((await (await page.request.get("/api/runs?limit=20")).json()) as { runs: { pinned: boolean }[] }).runs;
  expect(before.length).toBeGreaterThanOrEqual(3);
  expect(before.every((run) => !run.pinned)).toBe(true);
  await session.getByRole("button", { name: "Keep these" }).click();
  await expect(page.getByText("Kept 2 pictures in the history.")).toBeVisible();
  const after = ((await (await page.request.get("/api/runs?limit=20")).json()) as { runs: { pinned: boolean }[] }).runs;
  expect(after.filter((run) => run.pinned)).toHaveLength(2);
  // the pictures are ordinary runs in the Images tab
  await tab(page, "Images").click();
  await expect(page.locator("article.run-card")).toHaveCount(3);
});

test("a session can be deleted from the page, and the pictures stay in the history", async ({ page }) => {
  await tab(page, "Director").click();
  await page.getByLabel("What do you want?").fill(unique("a harbour"));
  await page.getByLabel("Rounds").selectOption("1");
  await page.getByRole("button", { name: "Find the picture" }).click();
  const session = page.getByRole("article", { name: /Creative director:/ }).first();
  await expect(session.locator(".badge").first()).toHaveText("Done", { timeout: 90_000 });
  await session.getByRole("button", { name: /^Delete the session/ }).click();
  await expect(page.getByTestId("no-sessions")).toBeVisible();
  expect(((await (await page.request.get("/api/runs?limit=20")).json()) as { runs: unknown[] }).runs.length).toBeGreaterThanOrEqual(3);
});

// ---------------------------------------------------------------------------------------------------------------- Story to screen
test("a story becomes a film that plays on the page and can be downloaded", async ({ page }) => {
  await tab(page, "Director").click();
  await page.getByRole("radio", { name: "Make a film" }).click();
  await page.getByLabel("What is the story?").fill(unique("a keeper and a lost fox"));
  await page.getByLabel("Scenes").selectOption("2");
  await page.getByLabel("Seconds each").fill("2");
  await page.getByLabel("Cross-fade").fill("0.5");
  await expect(page.getByText(/The film is about 4 seconds\./)).toBeVisible();
  await page.getByRole("button", { name: "Make the film" }).click();
  const story = page.getByRole("article", { name: /^Story:/ }).first();
  await expect(story.locator(".badge").first()).toHaveText("Done", { timeout: 120_000 });
  await expect(story.locator("video")).toBeVisible();
  await expect(story.getByRole("list", { name: "The scenes" }).getByRole("listitem")).toHaveCount(2);
  const href = (await story.getByRole("link", { name: "Download the film" }).getAttribute("href"))!;
  const film = await page.request.get(href);
  expect(film.status()).toBe(200);
  expect(film.headers()["content-type"]).toBe("video/mp4");
  expect(film.headers()["content-disposition"]).toContain("attachment");
  expect((await film.body()).subarray(4, 8).toString("ascii")).toBe("ftyp");
});

test("a film's form refuses a cross-fade that is too long before anything is sent", async ({ page }) => {
  await tab(page, "Director").click();
  await page.getByRole("radio", { name: "Make a film" }).click();
  await page.getByLabel("What is the story?").fill("a fox");
  await page.getByLabel("Seconds each").fill("2");
  await page.getByLabel("Cross-fade").fill("1.2");
  await expect(page.getByRole("alert")).toContainText("must be less than half the time a picture is shown");
  await expect(page.getByRole("button", { name: "Make the film" })).toBeDisabled();
});

// ---------------------------------------------------------------------------------------------------------------- the Photo lab
test("a Photo lab recipe fills the edit prompt with a note on where it belongs, and a finished edit has Before / after", async ({ page }) => {
  await useOptions(page, { mode: "edit" });
  await page.goto("/");
  await page.getByLabel("Photo lab").selectOption({ label: "Remove dust and sensor spots" });
  await expect(promptBox(page)).toHaveValue(/Remove the dust spots and small marks from the marked area/);
  await expect(page.getByTestId("photo-lab-note")).toContainText("Mark the part first");
  await page.getByTestId("tray-file-input").setInputFiles([{ name: "red.png", mimeType: "image/png", buffer: png(300, 200, RED, 255) }]);
  await expect(page.locator(".tray-tile")).toHaveCount(1);
  await expect(page.locator(".tray-progress")).toHaveCount(0, { timeout: 20_000 });
  await page.getByRole("button", { name: "Generate", exact: true }).click();
  const c = page.locator("article.run-card").first();
  await expect(c.locator(".badge").first()).toHaveText("Done", { timeout: 30_000 });
  await c.getByRole("button", { name: /Before \/ after/ }).click();
  const compare = page.getByRole("dialog", { name: /Compare/ });
  await expect(compare).toBeVisible();
  await expect(compare.locator("img")).toHaveCount(2);
  await expect(compare.getByText(/source image 1/)).toBeVisible();
});
