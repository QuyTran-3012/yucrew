import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";

test("opens registry and selects stages on desktop and mobile", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto("/");
  await page.getByRole("link", { name: "Agent Registry" }).first().click();
  await expect(page.getByRole("heading", { name: "Safety settings" })).toBeVisible();
  const nav = page.getByRole("navigation", { name: "Stages" });
  await nav.getByRole("button", { name: /Implement/ }).click();
  await expect(page).toHaveURL(/stage=implement/);
  for (const width of [1440, 1024, 390]) {
    await page.setViewportSize({ width, height: 900 });
    await expect(page.getByRole("heading", { name: "Safety settings" })).toBeVisible();
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
  }
  await page.getByRole("combobox", { name: "Stage" }).selectOption({ index: 1 });
  await expect(page).toHaveURL(/stage=/);
});

test("edits, checks and discards an agent draft", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("link", { name: "Agent Registry" }).first().click();
  const prompt = page.getByLabel("Prompt");
  await prompt.fill((await prompt.inputValue()) + "\nReview the handoff.");
  await page.getByRole("button", { name: "Save draft" }).click();
  await page.getByRole("button", { name: "Check", exact: true }).click();
  await expect(page.getByRole("listitem").filter({ hasText: "Passed" }).first()).toBeVisible();
  for (const width of [1440, 1024, 390]) {
    await page.setViewportSize({ width, height: 900 });
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
  }
  await page.getByRole("button", { name: "Discard draft" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Discard draft" }).click();
  await expect(page.getByRole("button", { name: "Check", exact: true })).toHaveCount(0);
});

test("asks before Back or the menu drops unsaved text", async ({ page }) => {
  await page.goto("/");
  const home = page.url();
  await page.getByRole("link", { name: "Agent Registry" }).first().click();
  const prompt = page.getByLabel("Prompt");
  await prompt.fill("My unsaved text");
  const dialog = page.getByRole("dialog");
  for (const leave of [
    () => page.evaluate(() => window.history.back()),
    () => page.getByRole("link", { name: "Agent fleet" }).first().click(),
  ]) {
    await leave();
    await dialog.getByRole("button", { name: "Cancel" }).click();
    await expect(dialog).toHaveCount(0);
    await expect(page).toHaveURL(/\/workspace\/agents/);
    await expect(prompt).toHaveValue("My unsaved text");
  }
  await page.evaluate(() => window.history.back());
  await dialog.getByRole("button", { name: "Leave" }).click();
  await expect(page).toHaveURL(home);
  await expect(page.getByRole("heading", { name: "Agent Registry" })).toHaveCount(0);
});

test("approves an edit, sees it in the history and rolls back", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("link", { name: "Agent Registry" }).first().click();
  await page
    .getByRole("navigation", { name: "Stages" })
    .getByRole("button", { name: /Implement/ })
    .click();
  const prompt = page.getByLabel("Prompt");
  await prompt.fill((await prompt.inputValue()) + "\nReview the handoff.");
  await page.getByRole("button", { name: "Save draft" }).click();
  await page.getByRole("button", { name: "Check", exact: true }).click();
  await page.getByLabel("Reason").fill("Clearer handoff");
  await expect(page.getByRole("button", { name: "Approve version 2" })).toBeDisabled();
  await page.getByLabel("I approve this draft without an evaluation.").check();
  await page.getByRole("button", { name: "Approve version 2" }).click();
  await expect(page.getByText("Version 2 is in use for new requests.")).toBeVisible();

  await page.getByRole("button", { name: "History" }).click();
  await expect(page.getByRole("cell", { name: "Clearer handoff" })).toBeVisible();
  for (const width of [1440, 1024, 390]) {
    await page.setViewportSize({ width, height: 900 });
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
  }
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.getByRole("button", { name: "Roll back" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("Reason").fill("Not better");
  await dialog.getByRole("button", { name: "Roll back" }).click();
  await expect(dialog).toHaveCount(0);
  await expect(page.getByRole("cell", { name: "Not better" })).toBeVisible();
  await expect(page.getByText("Version 1 is in use for new requests.")).toBeVisible();
});

test("turns a suggestion into a draft", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("link", { name: "Agent Registry" }).first().click();
  await page
    .getByRole("navigation", { name: "Stages" })
    .getByRole("button", { name: /Implement/ })
    .click();
  await page.getByRole("button", { name: "Suggestions (2)" }).click();
  await expect(page.getByText(/Codex passed 11 of 12 runs/)).toBeVisible();
  for (const width of [1440, 1024, 390]) {
    await page.setViewportSize({ width, height: 900 });
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
  }
  await page.getByRole("button", { name: "Create draft" }).first().click();
  await expect(page).toHaveURL(/tab=settings/);
  await expect(page.getByLabel("Prompt")).toHaveValue(/Explain the verification evidence/);
  await page.getByRole("button", { name: "Suggestions (1)" }).click();
  await expect(page.getByText("This stage already has a draft.", { exact: false })).toBeVisible();
  await expect(page.getByRole("button", { name: "Create draft" })).toBeDisabled();
});
