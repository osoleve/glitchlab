import { readFile } from "node:fs/promises";
import { expect, type Locator, type Page, test } from "@playwright/test";

/** These run against the real server and its simulated worker. Nothing here is stubbed. */

function watchPageErrors(page: Page): string[] {
  const errors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") errors.push(message.text());
  });
  page.on("pageerror", (error) => errors.push(error.message));
  return errors;
}

async function openExample(page: Page, name: string): Promise<void> {
  await page.goto("/");
  await expect(page.locator('.react-flow__node[data-id="loom"]')).toBeVisible();
  await page.getByRole("button", { name: "Open", exact: true }).click();
  await page.getByText(name).first().click();
  await expect(card(page, "experiment").getByRole("button", { name: "Play" })).toBeEnabled();
  // The camera glides to fit a graph it has just opened.
  let last = "";
  await expect
    .poll(async () => {
      const seen = JSON.stringify(await card(page, "site").boundingBox());
      const still = seen === last;
      last = seen;
      return still;
    })
    .toBe(true);
}

const card = (page: Page, id: string): Locator =>
  page.locator(`.react-flow__node[data-id="${id}"]`);

const chosenVisits = (page: Page): Promise<string[]> =>
  card(page, "site")
    .locator('button[data-visit][aria-pressed="true"]')
    .evaluateAll((cells) => cells.map((cell) => (cell as HTMLElement).dataset.visit ?? ""));

test("a person can play with the bass experiment and repeat what they did", async ({ page }) => {
  const errors = watchPageErrors(page);
  await openExample(page, "Lexical ambiguity patching");
  await card(page, "experiment").getByRole("button", { name: "Play" }).click();

  const bench = page.getByRole("dialog", { name: "Experiment: Which bass is it?" });
  await expect(bench.getByText("Simulated model")).toBeVisible();
  await expect(bench.getByText("Step 1 of 1")).toBeVisible();
  await expect(bench.getByText(/Instrument words: .*on the source/)).toHaveCount(0);

  const strength = bench.getByRole("spinbutton", { name: "Strength of Swap the meaning" });
  await strength.fill("1");
  await expect(bench.getByLabel("Reward", { exact: true })).toContainText("+4.77");
  await bench.getByRole("button", { name: "Random push" }).click();
  await expect(bench.getByText("Step 3 of 3")).toBeVisible();
  await expect(bench.getByLabel("Reward", { exact: true })).not.toContainText("+4.77");

  await bench.getByRole("button", { name: "Repeat all 3 steps and compare" }).click();
  await expect(bench.getByText("All 3 gave identical results.")).toBeVisible();

  // Moving back through the recording never adds to it.
  await bench.getByRole("slider", { name: "Recorded step" }).fill("1");
  await expect(bench.getByText("Step 2 of 3")).toBeVisible();
  await expect(strength).toHaveValue("1");

  await page.keyboard.press("Escape");
  await expect(bench).toBeHidden();
  expect(errors).toEqual([]);
});

test("choosing places on the canvas is one undoable step", async ({ page }) => {
  await openExample(page, "Lexical ambiguity patching");
  expect(await chosenVisits(page)).toEqual(["L2P2"]);
  const from = await card(page, "site").locator('[data-visit="L2P1"]').boundingBox();
  const to = await card(page, "site").locator('[data-visit="L4P3"]').boundingBox();
  if (!from || !to) throw new Error("The grid is not on screen.");
  await page.mouse.move(from.x + 4, from.y + 4);
  await page.mouse.down();
  await page.mouse.move((from.x + to.x) / 2, (from.y + to.y) / 2, { steps: 4 });
  await page.mouse.move(to.x + 4, to.y + 4, { steps: 4 });
  await page.mouse.up();
  await expect.poll(() => chosenVisits(page)).toHaveLength(9);
  await expect(card(page, "experiment")).toContainText("91 trials");

  await page.keyboard.press("Control+z");
  await expect.poll(() => chosenVisits(page)).toEqual(["L2P2"]);
  await expect(card(page, "experiment")).toContainText("11 trials");
});

test("a mistake is explained on the card that caused it", async ({ page }) => {
  await openExample(page, "Lexical ambiguity patching");
  await card(page, "source").locator("textarea").fill("Mira caught the trout.");
  await expect(card(page, "site")).toContainText(
    "“Mira caught the trout.” does not contain “bass”.",
  );
  await expect(card(page, "experiment").getByRole("button", { name: "Play" })).toBeDisabled();

  await card(page, "source").locator("textarea").fill("Mira caught the bass.");
  await expect(card(page, "experiment").getByRole("button", { name: "Play" })).toBeEnabled();
});

test("the same cards ask a new question without new code", async ({ page }) => {
  const errors = watchPageErrors(page);
  await openExample(page, "Lexical ambiguity patching");
  // From fish and instruments to bats and balls, by typing.
  await card(page, "target").locator("textarea").fill("Ada swung the bat.");
  await card(page, "source").locator("textarea").fill("Ada startled the bat.");
  await expect(card(page, "site")).toContainText("does not contain “bass”");
  await card(page, "site").getByRole("button", { name: "Token 3: bat" }).first().click();
  for (const [id, words] of [
    ["instruments", "ball, glove, helmet"],
    ["fish", "owl, cave, wings"],
  ]) {
    const remove = card(page, id).getByRole("button", { name: /^Remove/ });
    while ((await remove.count()) > 0) await remove.first().click();
    await card(page, id).getByPlaceholder("add a word").fill(words);
    await page.keyboard.press("Enter");
  }
  await expect(card(page, "experiment")).toContainText("11 trials");
  await page.getByRole("button", { name: "Run experiment" }).click();

  const bench = page.getByRole("dialog");
  await expect(bench.getByText("11 of 11 trials", { exact: false })).toBeVisible();
  await expect(bench.getByText("Self-patches changed nothing, as they should.")).toBeVisible();
  await expect(
    bench.getByRole("heading", { name: /Layer 2 · pass 2 · after the layer at/ }),
  ).toBeVisible();
  expect(errors).toEqual([]);
});

test("a run can be stopped, resumed, read, exported, and compared", async ({ page }) => {
  // Two sequential 327-trial runs each have a 20s limit, plus export and verification.
  test.setTimeout(60_000);
  const errors = watchPageErrors(page);
  await openExample(page, "Steering a word");
  await page.getByRole("button", { name: "Run experiment" }).click();
  const bench = page.getByRole("dialog");
  await bench.getByRole("button", { name: "Stop", exact: true }).click();
  await expect(bench.getByText("Stopped", { exact: true })).toBeVisible();
  const stopped = Number(
    (await bench.getByText(/of 327 trials on/).innerText()).match(/^(\d+) of/)?.[1],
  );
  expect(stopped).toBeLessThan(327);
  await bench.getByRole("button", { name: "Resume" }).click();
  await expect(bench.getByText(/^327 of 327 trials/)).toBeVisible({ timeout: 20_000 });
  await expect(bench.getByText(/It did on 3 of 3 cases/)).toBeVisible();

  // The heatmap and the curve follow one selection.
  const place = bench.getByRole("button", { name: /^Layer 4, pass 2: / });
  await place.click();
  await expect(place).toHaveAttribute("aria-pressed", "true");
  await bench.getByLabel("Order").selectOption("reward");
  await bench.getByRole("rowheader").getByRole("button").first().click();
  await expect(bench.getByLabel(/^Trial \d+$/)).toContainText("Likeliest next tokens");

  const download = page.waitForEvent("download");
  await bench.getByRole("link", { name: "Export run" }).click();
  const path = await (await download).path();

  await bench.getByRole("tab", { name: "Payload" }).click();
  await expect(bench.getByText("This experiment in words")).toBeVisible();

  await bench.getByLabel("Worker").selectOption("toy-float32");
  await bench.getByRole("button", { name: "Run 327 trials" }).click();
  await expect(bench.getByText(/^327 of 327 trials on Toy bench · float32/)).toBeVisible({
    timeout: 20_000,
  });
  await bench.getByRole("tab", { name: "History" }).click();
  const boxes = bench.getByRole("checkbox", { name: /^Compare Where does the river live/ });
  await boxes.nth(0).check();
  await boxes.nth(1).check();
  await bench.getByRole("button", { name: "Compare these two" }).click();
  await expect(bench.getByLabel("Comparison")).toContainText("Both ran the same experiment.");
  await expect(bench.getByLabel("Comparison")).toContainText("327 trials match");

  await bench.getByLabel("Import a payload, run or graph").setInputFiles({
    name: "run.zip",
    mimeType: "application/zip",
    buffer: await readFile(path),
  });
  await expect(bench.getByText("Run imported and verified.")).toBeVisible();
  expect(errors).toEqual([]);
});

test("an empty canvas says what each card still needs", async ({ page }) => {
  await page.goto("/");
  await expect(card(page, "loom")).toBeVisible();
  await page.getByRole("button", { name: "Open graph or template" }).click();
  await page.getByText("Empty graph").click();
  await expect(page.locator(".react-flow__node")).toHaveCount(0);
  await page.getByPlaceholder("Filter nodes").fill("Cases");
  await page.getByRole("button", { name: /^Cases The inputs to test/ }).click();
  await expect(page.locator(".react-flow__node")).toContainText("Connect Model and Target");
});
