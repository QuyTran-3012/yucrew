import { expect, test } from "@playwright/test";

test("pauses a project preview and resumes one request independently", async ({ page }) => {
  await page.goto("/requests");
  const list = page.getByRole("region", { name: "Requests & plans" });
  await expect(list.getByRole("row").nth(1)).toBeVisible();
  await page.getByRole("button", { name: "Pause all", exact: true }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByText(/requests will be paused/)).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  const requestKey = "REQ-079";
  await expect(dialog.locator("li").filter({ hasText: requestKey }).first()).toBeVisible();
  await dialog.getByRole("button", { name: "Confirm pause" }).click();
  await expect(dialog.getByRole("status").filter({ hasText: "Pause results received" })).toBeVisible();
  await dialog.getByRole("button", { name: "Close", exact: true }).last().click();
  await expect(dialog).toBeHidden();
  await expect(list.getByText("Paused").first()).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await page.goto(`/requests/${requestKey}`);
  await page.getByRole("button", { name: "Resume", exact: true }).click();
  await expect(page.getByText("Running", { exact: true }).first()).toBeVisible();
});
