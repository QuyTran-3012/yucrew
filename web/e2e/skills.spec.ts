import { expect, test } from "@playwright/test";

test("opens Skills at mobile width", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 800 });
  await page.goto("/workspace/skills");
  await expect(page.getByRole("heading", { name: "Skills", exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: /add a skill/i })).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
});

test("switches skill views and preserves the address", async ({ page }) => {
  await page.goto("/workspace/skills?view=stack");
  await expect(page.getByRole("tab", { name: "By stack" })).toHaveAttribute("aria-selected", "true");
  await expect(page.getByRole("heading", { name: "Always" })).toBeVisible();
  await page.getByRole("tab", { name: "By stage" }).click();
  await expect(page).toHaveURL(/view=stage/);
  await expect(page.getByRole("link", { name: /^Edit .+/ }).first()).toHaveAttribute(
    "href",
    /\/workspace\/agents\?stage=.+/,
  );
});

test("shows Vietnamese labels and fits at mobile width", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 800 });
  await page.addInitScript(() => localStorage.setItem("aegisflow.locale", "vi"));
  await page.goto("/workspace/skills");
  await expect(page.getByRole("tab", { name: "Theo stage" })).toBeVisible();
  await expect(page.getByText("Khi các quy tắc mâu thuẫn")).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
});

for (const locale of ["en", "vi"] as const) {
  test(`changes project and view at 375px (${locale})`, async ({ page }) => {
    await page.setViewportSize({ width: 375, height: 812 });
    await page.addInitScript((value) => localStorage.setItem("aegisflow.locale", value), locale);
    await page.goto("/workspace/skills");
    const project = page.getByRole("combobox", {
      name: locale === "en" ? "Show for project" : "Xem cho project",
    });
    await expect(project.locator("option").nth(1)).toBeAttached();
    await project.selectOption({ index: 1 });
    await expect(page.getByText(locale === "en" ? "Will be used" : "Sẽ bật").first()).toBeVisible();
    await expect(page.getByText(locale === "en" ? "Not used" : "Không bật").first()).toBeVisible();
    await page.getByRole("tab", { name: locale === "en" ? "By stack" : "Theo stack" }).click();
    await expect(page.getByRole("heading", { name: locale === "en" ? "Always" : "Luôn bật" })).toBeVisible();
    await expect(page.getByText(locale === "en" ? "Will be used" : "Sẽ bật").first()).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    await project.selectOption({ index: 0 });
    await expect(page.getByText(locale === "en" ? "Will be used" : "Sẽ bật")).toHaveCount(0);
    await page.getByRole("tab", { name: locale === "en" ? "By stage" : "Theo stage" }).click();
    await expect(page.getByText("unused-guide")).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  });
}
