import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";

for (const width of [1440, 1024, 390]) {
  test(`manager sections and accessibility at ${width}`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/manager");
    await expect(page.getByRole("table", { name: "System status" })).toBeVisible();
    for (const name of [
      "Waiting for you",
      "System status",
      "Projects",
      "Digest",
      "Recent decisions",
      "Limits",
    ]) {
      await expect(page.getByRole("heading", { name })).toBeVisible();
    }
    await expect(page.getByRole("link", { name: "Change token limits in Cost" })).toHaveAttribute(
      "href",
      "/cost",
    );
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
  });
}
