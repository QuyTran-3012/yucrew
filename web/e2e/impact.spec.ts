import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";

const situations = [
  ["REQ-074", "Confirmed places checked"],
  ["REQ-075", "Sent back to the agent"],
  ["REQ-076", "Sent back, then fixed"],
  ["REQ-077", "The code map was unavailable."],
  ["REQ-078", "Outside approved files"],
  ["REQ-079", "No confirmed uses found"],
] as const;

test.beforeEach(async ({ page }) => {
  await page.route("**/*", (route) =>
    ["127.0.0.1", "localhost"].includes(new URL(route.request().url()).hostname)
      ? route.continue()
      : route.abort(),
  );
});

for (const scheme of ["light", "dark"] as const)
  for (const width of [390, 1024, 1440]) {
    test(`Impact scenarios at ${width}px, ${scheme}`, async ({ page }) => {
      test.slow(); // tám trang trong một ca
      await page.setViewportSize({ width, height: 900 });
      await page.emulateMedia({ colorScheme: scheme });
      for (const [request, phrase] of situations) {
        await page.goto(`/runs/${request}?project=fixture-workspace&tab=result`);
        const impact = page.getByRole("region", { name: "Impact" });
        await expect(impact).toBeVisible();
        await expect(impact.getByText(phrase, { exact: false }).first()).toBeVisible();
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
      }
      await page.goto("/runs/REQ-073?project=fixture-workspace&tab=result");
      const many = page.getByRole("region", { name: "Impact" });
      const more = many.getByText("Show more (90)");
      await more.focus();
      await page.keyboard.press("Enter");
      await expect(many.getByText(/99\.ts:100/)).toBeVisible();
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
      await page.goto("/runs/REQ-078?project=fixture-workspace&tab=result");
      const impact = page.getByRole("region", { name: "Impact" });
      const option = impact.getByRole("radio", { name: /Change the plan/ });
      await option.focus();
      await page.keyboard.press("Space");
      await expect(option).toBeChecked();
      await impact.getByRole("button", { name: "Answer and continue" }).click();
      await expect(impact.getByText("You chose:", { exact: false })).toBeVisible();
      expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
      await page.getByRole("button", { name: "VI · Switch to Vietnamese" }).click();
      await expect(page.getByRole("region", { name: "Ảnh hưởng" })).toBeVisible();
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    });
  }
