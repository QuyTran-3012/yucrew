import { expect, test } from "@playwright/test";

for (const locale of ["en", "vi"] as const) {
  for (const width of [375, 1440]) {
    test(`skill confirmation fits ${width} in ${locale}`, async ({ page }) => {
      await page.setViewportSize({ width, height: 800 });
      await page.addInitScript((value) => localStorage.setItem("aegisflow.locale", value), locale);
      await page.goto("/workspace/skills");
      await page
        .getByLabel(
          locale === "en"
            ? "GitHub link of a skill, plugin or MCP server"
            : "Link GitHub của skill, plugin hoặc MCP",
        )
        .fill("https://github.com/example/skill");
      await page
        .getByRole("button", { name: locale === "en" ? "Read and sort" : "Đọc và phân loại" })
        .first()
        .click();
      await page
        .getByRole("button", { name: locale === "en" ? "Read and sort" : "Đọc và phân loại" })
        .last()
        .click();
      await page
        .getByRole("button", { name: locale === "en" ? "Select every AI stage" : "Chọn mọi stage dùng AI" })
        .click();
      await page
        .getByRole("button", { name: locale === "en" ? "Add skill" : "Thêm skill", exact: true })
        .click();
      await expect(page.getByRole("dialog")).toBeVisible();
      await expect
        .poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
        .toBe(true);
      await page.getByRole("button", { name: locale === "en" ? "Add" : "Thêm", exact: true }).click();
      await expect(
        page.getByText(locale === "en" ? /Added\. Takes effect/ : /Đã thêm\. Có hiệu lực/),
      ).toBeVisible();
    });
  }
}
