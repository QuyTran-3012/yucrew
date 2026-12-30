import AxeBuilder from "@axe-core/playwright";
import type { Page } from "@playwright/test";
import { expect, test } from "./support/review";

const widths = [1440, 390];
const tabs = [
  ["waiting", "Waiting for you (3)", "PATCH must keep the fields it was not sent"],
  ["project", "This project", "Old build command"],
  ["shared", "Shared", "Keep accessible names on icon buttons"],
  ["proposals", "Proposals", "+ Keep unsent fields when handling PATCH."],
] as const;

async function check(page: Page) {
  const found = await new AxeBuilder({ page }).analyze();
  expect(found.violations.map((item) => `${item.id}: ${item.nodes[0]?.target}`)).toEqual([]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
}

test("keyboard moves through the tabs and each keeps its address", async ({ page }) => {
  await page.goto("/knowledge");
  await expect(page.getByText(tabs[0][2])).toBeVisible();
  await expect(page.getByText(/retrieval is switched off/)).toBeVisible();
  await page.getByRole("tab", { name: tabs[0][1] }).focus();
  for (const [name, label, text] of tabs.slice(1)) {
    await page.keyboard.press("ArrowRight");
    await expect(page.getByRole("tab", { name: label })).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(page.getByText(text).first()).toBeVisible();
    expect(page.url()).toContain(`tab=${name}`);
  }
  await page.reload();
  await expect(page.getByRole("tab", { name: "Proposals" })).toHaveAttribute("aria-selected", "true");
});

test("edits, submits, approves, publishes with a confirmation and revokes", async ({ page }) => {
  await page.goto("/knowledge");
  await page.getByRole("link", { name: "Skip the failing test while fixing a PATCH route" }).click();
  await page.getByRole("link", { name: "Version 1" }).click();
  await expect(page.getByText(/contradicts the rule “tests.skip” in AGENTS.md/)).toBeVisible();
  await page.getByRole("button", { name: "Edit as new draft" }).click();
  await page.getByLabel("Draft text").fill("Keep the failing test and fix the route.");
  await check(page);
  await page.getByRole("button", { name: "Save draft" }).click();
  const dialog = page.getByRole("dialog");
  for (const name of ["Submit for approval", "Approve"]) {
    const button = page.getByRole("button", { name, exact: true });
    await button.focus();
    await page.keyboard.press("Enter");
    await dialog.getByRole("button", { name: "Confirm" }).click();
    await expect(dialog).toHaveCount(0);
  }
  const publish = page.getByRole("button", { name: "Publish", exact: true });
  await publish.click();
  await page.keyboard.press("Escape");
  await expect(publish).toBeFocused();
  await publish.click();
  const accept = dialog.getByLabel("Not measured; publish anyway");
  await expect(accept).not.toBeChecked();
  await check(page);
  await dialog.getByRole("button", { name: "Confirm" }).click();
  await expect(dialog.getByRole("alert")).toContainText("Confirm that you want to publish");
  await accept.check();
  await dialog.getByRole("button", { name: "Confirm" }).click();
  await expect(page.getByText("Published", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Revoke this version" }).click();
  await expect(dialog.getByText(/refuses the results of runs/)).toBeVisible();
  await check(page);
  await dialog.getByRole("radio", { name: /Outdated/ }).check();
  await dialog.getByRole("button", { name: "Confirm" }).click();
  await expect(page.getByText("Revoked", { exact: true })).toBeVisible();
  await page.reload();
  await expect(page.getByText("Revoked", { exact: true })).toBeVisible();
});

for (const width of widths)
  test(`each tab and a version have no axe violation or page scroll at ${width}px`, async ({
    page,
  }, info) => {
    test.skip(info.project.name !== "desktop-1440", "the width is set by the test");
    test.slow(); // Quét nhiều tab trong một bài: hơn 12 giây ngay cả khi máy rảnh.
    await page.setViewportSize({ width, height: 900 });
    const shots = process.env.K14_SHOTS;
    async function capture(name: string) {
      await check(page);
      if (shots)
        await page.screenshot({
          path: `${shots}/${name}-${width}.png`,
          fullPage: true,
          animations: "disabled",
        });
    }
    for (const [name, , text] of tabs) {
      await page.goto(`/knowledge?tab=${name}`);
      await expect(page.getByText(text).first()).toBeVisible();
      await capture(name);
    }
    await page.goto("/knowledge?source=ks-patch&version=kv-patch-1&scope=project");
    await expect(page.getByRole("region", { name: "Text" })).toBeVisible();
    await capture("version");
    await page.goto("/knowledge?source=ks-guide&version=kv-guide-2&scope=project");
    await expect(page.getByRole("region", { name: "Changes from the previous version" })).toBeVisible();
    await capture("version-diff");
    await page.goto("/knowledge?source=ks-patch&scope=project");
    await expect(page.getByRole("heading", { name: "Origins" })).toBeVisible();
    await capture("source");
  });
