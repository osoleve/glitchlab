import { readFile } from "node:fs/promises";
import { expect, type Locator, type Page, test } from "@playwright/test";

/** The bank experiment, from its cards to the sum behind one cell. Real server, toy worker. */

const FRESH = "http://127.0.0.1:8799";

const card = (page: Page, id: string): Locator =>
  page.locator(`.react-flow__node[data-id="${id}"]`);

async function openBank(page: Page): Promise<void> {
  await page.goto("/");
  await expect(card(page, "loom")).toBeVisible();
  await page.getByRole("button", { name: "Open", exact: true }).click();
  await page.getByText("Two edits, one word").first().click();
  await expect(card(page, "experiment").getByRole("button", { name: "Play" })).toBeEnabled();
}

const number = (text: string): number =>
  Number(
    text
      .replace("−", "-")
      .replace("+", "")
      .match(/-?\d+(\.\d+)?/)?.[0],
  );

/** Show the River and Money contrast as an interaction, and return the surface. */
async function lookAtInteraction(bench: Locator): Promise<Locator> {
  await expect(bench.getByText(/^17 of 17 trials/)).toBeVisible();
  const surface = bench.getByRole("region", { name: "Both strengths at once" });
  await surface.getByLabel("Show").selectOption({ label: "River − Money" });
  await surface.getByRole("button", { name: "Interaction", exact: true }).click();
  return surface;
}

const cell = (surface: Locator, x: string, y: string): Locator =>
  surface
    .getByRole("button", {
      name: new RegExp(`^Across ${x}, up ${y}:`),
    })
    .first();

/** Read the four cells and the sum from the page, and do the arithmetic again. */
async function checkSum(surface: Locator): Promise<{ total: number; trials: string[] }> {
  const rows = surface.getByLabel("Selected cell").getByRole("table").first().getByRole("row");
  const values: number[] = [];
  const trials: string[] = [];
  for (const row of await rows.all()) {
    values.push(number(await row.getByRole("cell").last().innerText()));
    const trial = row.getByRole("button", { name: /^trial \d+$/ });
    if (await trial.count()) trials.push(await trial.innerText());
  }
  const [both, xOnly, yOnly, neither, total] = values;
  expect(both - xOnly - yOnly + neither).toBeCloseTo(total, 5);
  return { total, trials };
}

test("the bank experiment shows where the interaction changes sign, and why", async ({
  page,
  browser,
}) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("console", (message) => {
    if (message.type() === "error") errors.push(message.text());
  });
  await openBank(page);
  const point = card(page, "read-site").getByLabel("Point in the layer for At the final “the”");
  await expect(point).toHaveValue("mix_output");
  await page.getByRole("button", { name: "Run experiment" }).click();
  const bench = page.getByRole("dialog");

  let surface = await lookAtInteraction(bench);
  await expect(
    surface.getByText("Layer 4 · pass 3 · what it read, at the last token, token 6"),
  ).toBeVisible();
  await expect(cell(surface, "1", "1")).toHaveText(/−0\.115/);
  await expect(cell(surface, "0", "1")).toHaveText(/^0\.000/);
  await expect(
    surface.getByText("The 0, 0 cell matches the untouched control exactly."),
  ).toBeVisible();
  const first = await checkSum(surface);
  expect(first.total).toBeCloseTo(-0.114553, 5);
  expect(first.trials).toEqual(["trial 16", "trial 6", "trial 12", "trial 2"]);

  // The panel was open while the run was still going, and fills in once the trial is there.
  await expect(surface.getByLabel("Selected cell")).toContainText("Likeliest next tokens");

  // Arrow keys walk the grid, and the evidence follows.
  await cell(surface, "1", "1").focus();
  await page.keyboard.press("ArrowLeft");
  await page.keyboard.press("ArrowDown");
  await expect(cell(surface, "0.75", "0.5")).toBeFocused();
  await expect(surface.getByLabel("Selected cell")).toContainText(
    "Change the meaning 0.75, Turn down the later read 0.5",
  );
  // The choice survives a change of quantity.
  await surface.getByLabel("Show").selectOption({ label: "Reward" });
  await expect(cell(surface, "0.75", "0.5")).toHaveAttribute("aria-pressed", "true");

  // Now the same edit, one step later in the layer.
  await page.keyboard.press("Escape");
  await point.selectOption({ label: "After the layer" });
  await expect(card(page, "experiment").getByRole("button", { name: "Play" })).toBeEnabled();
  await page.getByRole("button", { name: "Run experiment" }).click();
  await expect(
    bench.getByText("Layer 4 · pass 3 · after the layer, at the last token, token 6"),
  ).toBeVisible();
  surface = await lookAtInteraction(bench);
  await expect(cell(surface, "1", "1")).toHaveText(/\+0\.084/);
  await expect(cell(surface, "0.5", "1")).toHaveText(/−0\.0169/);
  await cell(surface, "1", "1").click();
  const second = await checkSum(surface);
  expect(second.total).toBeCloseTo(0.084133, 5);

  // Both pictures on one scale.
  await surface.getByLabel("Beside").selectOption({ index: 1 });
  await expect(surface.getByRole("heading", { name: /^Beside it/ })).toBeVisible();
  await expect(surface.getByLabel("Selected cell")).toContainText("The other run has −0.1146");

  // Down to single tokens, and then the receipt.
  await surface.getByText(/^Raw token scores in trial 16/).click();
  await expect(surface.getByLabel("Selected cell")).toContainText("vault");
  await surface.getByRole("button", { name: "trial 16", exact: true }).click();
  const trial = bench.getByLabel("Trial 16", { exact: true });
  await expect(trial).toContainText("Recalculated from its measurements, and it matches.");
  await expect(trial).toContainText("Watched places");
  await trial.getByText("Edits, arrays, and digests").click();
  await expect(trial).toContainText(/moved [\d.]+ [0-9a-f]{6}/);

  await trial.getByRole("button", { name: /^Close/ }).click();

  // Out of this machine, and into an empty one, through the file picker.
  const leaving = page.waitForEvent("download");
  await bench.getByRole("link", { name: "Export run" }).click();
  const archive = await (await leaving).path();
  await page.keyboard.press("Escape");
  await expect(bench).toBeHidden();
  const leavingGraph = page.waitForEvent("download");
  await page.getByRole("button", { name: "Download this graph" }).click();
  const graph = await leavingGraph;
  expect(graph.suggestedFilename()).toBe("Two-edits-one-word.graph.json");

  const elsewhere = await browser.newPage({ acceptDownloads: true });
  await elsewhere.route("**/api/**", async (route) => {
    const url = new URL(route.request().url());
    await route.fulfill({
      response: await route.fetch({ url: `${FRESH}${url.pathname}${url.search}` }),
    });
  });
  await elsewhere.goto("/");
  await expect(card(elsewhere, "loom")).toBeVisible();
  await elsewhere.getByRole("button", { name: "Experiment runs and recordings" }).click();
  const fresh = elsewhere.getByRole("dialog");
  const choosing = elsewhere.waitForEvent("filechooser");
  await fresh.getByRole("button", { name: /Import a payload, run or graph/ }).click();
  await (await choosing).setFiles({
    name: "run.zip",
    mimeType: "application/zip",
    buffer: await readFile(archive),
  });
  await expect(fresh.getByText("Run imported and verified.")).toBeVisible();
  await fresh
    .getByRole("button", { name: "Can a later read cancel a changed meaning?" })
    .first()
    .click();
  const reopened = await lookAtInteraction(fresh);
  await expect(cell(reopened, "1", "1")).toHaveText(/\+0\.084/);
  expect((await checkSum(reopened)).total).toBe(second.total);

  // The editable graph comes back on its own, with its choices intact.
  await elsewhere.keyboard.press("Escape");
  await elsewhere.getByRole("button", { name: "Open", exact: true }).click();
  const picking = elsewhere.waitForEvent("filechooser");
  await elsewhere.getByLabel("Open a graph file").click();
  await (await picking).setFiles(
    await graph.path().then(async (path) => ({
      name: graph.suggestedFilename(),
      mimeType: "application/json",
      buffer: await readFile(path),
    })),
  );
  await expect(card(elsewhere, "experiment")).toContainText("17 trials");
  await expect(
    card(elsewhere, "read-site").getByLabel("Point in the layer for At the final “the”"),
  ).toHaveValue("residual_after_layer");
  await elsewhere.close();
  expect(errors).toEqual([]);
});

test("a reward that does not add up is named, and never wins", async ({ page }) => {
  await openBank(page);
  await card(page, "experiment").getByRole("button", { name: "Play" }).click();
  const bench = page.getByRole("dialog");
  await bench.getByLabel("Worker").selectOption("overpaid");
  await bench.getByRole("button", { name: "Run 17 trials" }).click();
  await expect(bench.getByText(/^17 of 17 trials/)).toBeVisible({ timeout: 20_000 });
  await expect(bench.getByRole("alert").first()).toContainText("One trial is disputed.");
  const surface = bench.getByRole("region", { name: "Both strengths at once" });
  const corner = cell(surface, "1", "1");
  await expect(corner).toHaveAccessibleName(/disputed/i);
  await expect(corner).not.toHaveText(/7\.1|2\.1/);
  // A real zero is still a number, beside a cell that has none.
  await expect(cell(surface, "0", "0")).toHaveText(/^0\.00/);
  // The measurements themselves hold up, so a contrast built on them still has a value.
  await surface.getByLabel("Show").selectOption({ label: "River − Money" });
  await expect(corner).toHaveText(/−2\.78/);

  await bench.getByRole("button", { name: "Look at it" }).click();
  const trial = bench.getByLabel("Trial 16", { exact: true });
  await expect(trial).toContainText("The worker claimed +7.106329");
  await expect(trial).toContainText("Recalculated here from the same measurements: +2.106329");
  await expect(bench.getByLabel("Kind")).toContainText("Disputed 1");

  // The same worker, live. A search that starts on the disputed corner has to end elsewhere.
  await bench.getByRole("tab", { name: "Play" }).click();
  await expect(bench.getByText("Step 1 of 1")).toBeVisible();
  for (const name of ["Change the meaning", "Turn down the later read"]) {
    await bench.getByRole("spinbutton", { name: `Strength of ${name}` }).fill("1");
  }
  await expect(bench.getByRole("alert").first()).toContainText("Disputed reward, not used.");
  await expect(bench.getByLabel("Reward", { exact: true })).toContainText("No usable reward");
  await bench.getByRole("button", { name: "Go", exact: true }).click();
  await expect(bench.getByRole("button", { name: "Go", exact: true })).toBeVisible({
    timeout: 20_000,
  });
  await expect(bench.getByRole("alert")).toHaveCount(0);
  const reward = number(
    await bench
      .getByLabel("Reward", { exact: true })
      .getByText(/^[+−]\d/)
      .first()
      .innerText(),
  );
  expect(reward).toBeGreaterThan(1);
  expect(reward).toBeLessThan(2.11);
});

test("the pad moves both strengths and shows only what was measured", async ({ page }) => {
  await openBank(page);
  await card(page, "experiment").getByRole("button", { name: "Play" }).click();
  const bench = page.getByRole("dialog");
  await expect(bench.getByText("Step 1 of 1")).toBeVisible();
  const surface = bench.getByRole("region", { name: "Both strengths at once" });
  const pad = surface.getByRole("slider");
  await pad.focus();
  await page.keyboard.press("ArrowRight");
  await page.keyboard.press("ArrowUp");
  await expect(
    bench.getByRole("spinbutton", { name: "Strength of Change the meaning" }),
  ).toHaveValue("0.05");
  await expect(
    bench.getByRole("spinbutton", { name: "Strength of Turn down the later read" }),
  ).toHaveValue("0.05");

  const box = await pad.boundingBox();
  if (!box) throw new Error("The pad is not on screen.");
  // Hold the answer back to see what was asked beside what is known.
  let release = () => {};
  const held = new Promise<void>((resolve) => {
    release = resolve;
  });
  await page.route("**/steps", async (route) => {
    await held;
    await route.continue();
  });
  await page.mouse.click(box.x + box.width - 16, box.y + 16);
  await expect(surface.getByText(/Asked for 1, 1\./)).toBeVisible();
  await expect(surface.getByText(/Showing 0\.05, 0\.05 until it arrives/)).toBeVisible();
  release();
  await expect(surface.getByText(/Measured at 1, 1\./)).toBeVisible();

  await surface.getByLabel("Show").selectOption({ label: "River − Money" });
  await surface.getByRole("button", { name: "Interaction", exact: true }).click();
  await expect(surface).toContainText("No number");
  await surface.getByRole("button", { name: "Measure the 2 missing points" }).click();
  await expect(surface).toContainText("−0.1146");
  await expect(surface.getByText(/Measured at 1, 1\./)).toBeVisible();
});

for (const [width, height] of [
  [1280, 720],
  [820, 900],
]) {
  test(`the surface fits a ${width} by ${height} window`, async ({ page }, info) => {
    test.skip(info.project.name !== "chromium-1365x768", "One project covers a fixed window.");
    await page.setViewportSize({ width: 1365, height: 768 });
    await openBank(page);
    await page.getByRole("button", { name: "Run experiment" }).click();
    await page.setViewportSize({ width, height });
    const bench = page.getByRole("dialog");
    const surface = await lookAtInteraction(bench);
    for (const [x, y] of [
      ["0", "0"],
      ["1", "1"],
    ]) {
      await expect(cell(surface, x, y)).toBeInViewport({ ratio: 1 });
    }
    const overflow = await bench.evaluate((node) => node.scrollWidth - node.clientWidth);
    expect(overflow).toBeLessThanOrEqual(0);
    if (width >= 1280) {
      await expect(
        surface.getByLabel("Selected cell").getByText("−0.114553").first(),
      ).toBeInViewport();
    }
  });
}
