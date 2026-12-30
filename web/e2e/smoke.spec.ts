import { expect, test } from "@playwright/test";
test("redirects to overview without console errors", async ({ page }) => {
  const errors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") errors.push(message.text());
  });
  await page.goto("/");
  await expect(page).toHaveURL(/\/overview$/);
  await expect(page.getByRole("heading", { name: "Overview" })).toBeVisible();
  expect(errors).toEqual([]);
});
test("opens CLI and accounts from workspace navigation", async ({ page }) => {
  await page.goto("/overview");
  await page.getByRole("link", { name: "Accounts & models" }).click();
  await expect(page).toHaveURL(/\/workspace\/runtime$/);
  await expect(page.getByRole("heading", { name: "Accounts & models" })).toBeVisible();
});
