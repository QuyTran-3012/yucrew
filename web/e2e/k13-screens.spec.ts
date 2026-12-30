import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

const fits = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth);

async function sound(page: Page) {
  expect(await fits(page)).toBe(true);
  const result = await new AxeBuilder({ page }).analyze();
  const severe = result.violations.filter((v) => ["serious", "critical"].includes(v.impact ?? ""));
  expect(severe.map((v) => `${v.id}: ${v.nodes[0]?.target}`)).toEqual([]);
}

test("manager, audit and guardrails open from the menu and are accessible", async ({ page }) => {
  test.slow(); // sáu lượt quét accessibility trong một bài
  const errors: string[] = [];
  page.on("console", (message) => message.type() === "error" && errors.push(message.text()));
  page.on("pageerror", (error) => errors.push(error.message));
  await page.goto("/overview");
  await page.getByRole("link", { name: "Manager", exact: true }).click();
  await expect(page.getByRole("table", { name: "Waiting for you" })).toBeVisible();
  await page.getByLabel("Period").selectOption("7d");
  await expect(page).toHaveURL(/period=7d/);
  await sound(page);
  await page.getByRole("link", { name: "Audit log", exact: true }).click();
  const audit = page.getByRole("table", { name: "Audit" });
  await expect(audit).toBeVisible();
  await page.getByRole("button", { name: "Load more" }).click();
  await expect(audit.getByRole("row")).toHaveCount(5);
  await page.getByLabel("Source").selectOption("approval");
  await expect(audit.getByRole("row")).toHaveCount(2);
  await page.goBack();
  await expect(page.getByLabel("Source")).toHaveValue("");
  await sound(page);
  await page.getByRole("link", { name: "Guardrails", exact: true }).click();
  await expect(page.getByRole("table", { name: "Sandbox slots" })).toBeVisible();
  await sound(page);
  await page.getByRole("link", { name: "Settings", exact: true }).click();
  await expect(page.getByRole("heading", { name: "General" })).toBeVisible();
  await sound(page);
  await page.getByRole("link", { name: "Accounts & models", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Switch account when quota runs out" })).toBeVisible();
  await sound(page);
  await page.getByRole("tab", { name: /CLI and scheduling/ }).click();
  await expect(page.getByRole("heading", { name: "Running now" })).toBeVisible();
  await sound(page);
  expect(errors).toEqual([]);
});

test("a request says what it waits for and keeps the page usable", async ({ page }) => {
  await page.goto("/requests/REQ-079");
  await expect(page.getByRole("heading", { name: "Dependencies" })).toBeVisible();
  await sound(page);
});
