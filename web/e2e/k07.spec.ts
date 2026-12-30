import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
for (const colorScheme of ["light", "dark"] as const) {
  test(`context and agents are accessible on mobile in ${colorScheme}`, async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 800 });
    await page.emulateMedia({ colorScheme });
    await page.goto("/runs/REQ-071");
    await expect(page.getByText(/^Context ·/)).toBeVisible();
    await expect(page.getByText(/estimated tokens/)).toBeVisible();
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await page.goto("/runs/REQ-079");
    await expect(page.getByText(/Required rules conflict/)).toBeVisible();
    await expect(page.getByText(/AGENTS\.md:2/)).toBeVisible();
    await page.goto("/workspace/agents");
    await expect(page.getByRole("heading", { name: "Agent Registry" })).toBeVisible();
    await expect(page.getByRole("combobox", { name: "Stage" })).toBeVisible();
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  });
}

for (const locale of ["en", "vi"] as const) {
  test(`refined plan opens by keyboard at 375px (${locale})`, async ({ page }) => {
    await page.setViewportSize({ width: 375, height: 812 });
    await page.addInitScript((value) => {
      localStorage.setItem("aegisflow.locale", value);
      if (!localStorage.getItem("aegisflow-studio-fixture"))
        localStorage.setItem("aegisflow-studio-fixture", "invalid");
    }, locale);
    await page.goto("/runs/REQ-071");
    await page.waitForFunction(
      () => localStorage.getItem("aegisflow-studio-fixture")?.startsWith("{") ?? false,
    );
    await page.evaluate(() => {
      const key = "aegisflow-studio-fixture";
      const stored = JSON.parse(localStorage.getItem(key)!);
      const project = stored.projects.find(
        (item: { projectId: string }) => item.projectId === "fixture-workspace",
      );
      const request = project.requests.find((item: { data: { key: string } }) => item.data.key === "REQ-071");
      const plan = request.plans.at(-1);
      plan.refinement = {
        approvedVersion: plan.data.version,
        approvedDigest: plan.data.digest,
        approvedPlan: structuredClone(plan.data),
        pieces: [
          { taskKey: "TASK-6", splitFrom: "TASK-3" },
          { taskKey: "TASK-7", splitFrom: "TASK-3" },
        ],
      };
      localStorage.setItem(key, JSON.stringify(stored));
    });
    await page.goto("/requests/REQ-071");
    const summary = page.getByText(locale === "vi" ? "Xem bản đã duyệt" : "View approved plan");
    await expect(summary).toBeVisible();
    await summary.focus();
    await page.keyboard.press("Enter");
    await expect(summary.locator("..")).toHaveAttribute("open", "");
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  });
}
