import { expect, test } from "@playwright/test";

test("system page fits mobile and opens cleanup", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 800 });
  await page.goto("/admin/system");
  await expect(page.getByRole("heading", { name: /Docker &/ })).toBeVisible();
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await page.getByRole("button", { name: /Review and clean|Xem và dọn/ }).click();
  await expect(page.getByRole("dialog")).toBeVisible();
});
