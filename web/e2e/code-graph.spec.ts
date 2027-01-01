import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";

test.beforeEach(async ({ page }) => {
  await page.route("**/*", (route) => {
    const host = new URL(route.request().url()).hostname;
    return ["127.0.0.1", "localhost"].includes(host) ? route.continue() : route.abort();
  });
});

for (const colorScheme of ["light", "dark"] as const) {
  for (const width of [390, 1024, 1440]) {
    test(`repository graph at ${width}px in ${colorScheme}`, async ({ page }) => {
      await page.setViewportSize({ width, height: 900 });
      await page.emulateMedia({ colorScheme });
      await page.goto("/workspace/repositories/repository-1?project=fixture-workspace");
      await expect(page.getByRole("heading", { name: "Code graph" })).toBeVisible();
      await expect(page.getByRole("switch", { name: "Use code graph" })).toBeVisible();
      await expect(page.getByText("Nothing is written into your repository.")).toBeVisible();
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
      expect(
        (await new AxeBuilder({ page }).analyze()).violations.filter(
          (v) => v.impact === "serious" || v.impact === "critical",
        ),
      ).toEqual([]);
      await page.getByRole("button", { name: "VI · Switch to Vietnamese" }).click();
      await expect(page.getByRole("heading", { name: "Bản đồ mã" })).toBeVisible();
      await expect(page.getByRole("switch", { name: "Dùng bản đồ mã" })).toBeVisible();
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
      await page.goto("/admin/settings");
      await expect(page.getByRole("heading", { name: "Bản đồ mã" })).toBeVisible();
      const promptSwitch = page.getByRole("switch", { name: "Đưa bản đồ vào prompt" });
      await promptSwitch.click();
      await expect(promptSwitch).toHaveAttribute("aria-checked", "true");
      await page.getByRole("button", { name: "Sửa giới hạn token bản đồ" }).click();
      await page.getByRole("dialog").getByLabel("Giới hạn token của bản đồ").fill("500");
      await page.getByRole("dialog").getByRole("button", { name: "Lưu" }).click();
      await expect(page.getByText("Giới hạn token của bản đồ: 500")).toBeVisible();
      const settingSwitch = page.getByRole("switch", { name: /Dùng bản đồ mã Notes \/ notes/ });
      await expect(settingSwitch).toBeVisible();
      await expect(settingSwitch).toHaveAttribute("aria-checked", "true");
      await settingSwitch.focus();
      await page.keyboard.press("Space");
      await expect(settingSwitch).toHaveAttribute("aria-checked", "false");
      await expect(settingSwitch).toBeFocused();
      await page.keyboard.press("Space");
      await expect(settingSwitch).toHaveAttribute("aria-checked", "true");
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
      expect(
        (await new AxeBuilder({ page }).analyze()).violations.filter(
          (v) => v.impact === "serious" || v.impact === "critical",
        ),
      ).toEqual([]);
      await page.getByRole("button", { name: "EN · Chuyển sang tiếng Anh" }).click();
      await expect(page.getByRole("heading", { name: "Code graph" })).toBeVisible();
      await expect(page.getByRole("switch", { name: /Use code graph Notes \/ notes/ })).toHaveAttribute(
        "aria-checked",
        "true",
      );
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    });
  }
}
