import AxeBuilder from "@axe-core/playwright";
import type { Page } from "@playwright/test";
import { expect, test } from "./support/review";

const widths = [1440, 390];
const tabs = [
  ["release", "Release", "This build may not be used"],
  ["cases", "Cases", "gate-pr-stale"],
  ["versions", "Versions", "First release"],
  ["office", "AI Office", "No AI Office export"],
] as const;

async function check(page: Page) {
  const found = await new AxeBuilder({ page }).analyze();
  expect(found.violations.map((item) => `${item.id}: ${item.nodes[0]?.target}`)).toEqual([]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
}

test("keyboard moves through the tabs and each keeps its address", async ({ page }) => {
  await page.goto("/evaluations");
  await expect(page.getByRole("heading", { name: "This build may not be used" })).toBeVisible();
  await page.getByRole("tab", { name: "Release" }).focus();
  for (const [name, label, text] of tabs.slice(1)) {
    await page.keyboard.press("ArrowRight");
    await expect(page.getByRole("tab", { name: label })).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(page.getByText(text).first()).toBeVisible();
    expect(page.url()).toContain(`tab=${name}`);
  }
  await page.reload();
  await expect(page.getByRole("tab", { name: "AI Office" })).toHaveAttribute("aria-selected", "true");
});

test("version changes lead to Agent Registry", async ({ page }) => {
  await page.goto("/evaluations?tab=versions");
  await expect(page.getByRole("button", { name: /^(Activate|Roll back)$/ })).toHaveCount(0);
  await expect(page.getByRole("main").getByRole("link", { name: "Agent Registry" })).toHaveAttribute(
    "href",
    "/workspace/agents",
  );
  await check(page);
});

for (const width of widths)
  test(`each tab has no axe violation or page scroll at ${width}px`, async ({ page }, info) => {
    test.skip(info.project.name !== "desktop-1440", "the width is set by the test");
    test.slow(); // Quét nhiều tab trong một bài: hơn 12 giây ngay cả khi máy rảnh.
    await page.setViewportSize({ width, height: 900 });
    const shots = process.env.K16_SHOTS;
    for (const [name, , text] of tabs) {
      await page.goto(`/evaluations?tab=${name}`);
      await expect(page.getByText(text).first()).toBeVisible();
      await check(page);
      if (shots)
        await page.screenshot({
          path: `${shots}/${name}-${width}.png`,
          fullPage: true,
          animations: "disabled",
        });
    }
    await page.goto("/evaluations?tab=cases&case=gate-pr-stale&version=1");
    await expect(page.getByRole("list", { name: "Stages" }).first()).toBeVisible();
    await check(page);
    await page.goto("/evaluations?tab=versions");
    await page.getByRole("button", { name: "Compare" }).click();
    await expect(page.getByRole("region", { name: "Simulated" })).toBeVisible();
    await check(page);
    if (shots)
      await page.screenshot({
        path: `${shots}/compare-${width}.png`,
        fullPage: true,
        animations: "disabled",
      });
  });
