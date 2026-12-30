import { expect, test } from "@playwright/test";

for (const locale of ["en", "vi"] as const) {
  test(`library summary fits at 375px (${locale})`, async ({ page }) => {
    await page.setViewportSize({ width: 375, height: 812 });
    await page.addInitScript((value) => localStorage.setItem("aegisflow.locale", value), locale);
    await page.goto("/library");
    await expect(page.getByRole("heading", { name: "Library", exact: true })).toBeVisible();
    await expect(
      page
        .locator("#main-content")
        .getByRole("link", { name: locale === "en" ? "Knowledge & rules" : "Kiến thức & quy tắc" }),
    ).toBeVisible();
    await expect(
      page.getByRole("searchbox", { name: locale === "en" ? "Search library" : "Tìm trong thư viện" }),
    ).toBeVisible();
    await expect(page.getByText(/(?:Used by|Được dùng bởi):/)).toBeVisible();
    await page.getByRole("link", { name: "TypeScript" }).click();
    await expect(page.locator("#main-content").getByRole("link", { name: "Notes" })).toHaveAttribute(
      "href",
      "/workspace/repositories?project=fixture-workspace",
    );
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    await page.locator("#main-content").getByRole("link", { name: "Library" }).click();
    const history = page
      .locator("details")
      .filter({
        has: page.locator("summary", { hasText: locale === "en" ? "Releases" : "Các bản phát hành" }),
      })
      .first();
    await expect(history).not.toHaveAttribute("open", "");
    await history.locator("summary").click();
    await expect(history).toHaveAttribute("open", "");
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  });
}
