import { expect, test } from "./support";

test("changes package installation from the settings page", async ({ page, password }) => {
  await page.goto("/login");
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page).toHaveURL(/\/overview/);
  await page.goto("/admin/settings");

  const row = page
    .locator("article")
    .filter({ has: page.getByRole("heading", { name: "Install packages" }) });
  await expect(row).toContainText("Off");
  const action = row.getByRole("button");
  await action.click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("Change from Off to On");
  await expect(dialog).toContainText("download and run dependency code");
  await dialog.getByRole("button", { name: "Enable Install packages" }).click();
  await expect(row).toContainText("On");
  expect(await action.evaluate((element) => element === document.activeElement)).toBe(true);

  for (const width of [360, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    await expect(page.locator("body")).toHaveJSProperty(
      "scrollWidth",
      await page.locator("body").evaluate((el) => el.clientWidth),
    );
  }
});
