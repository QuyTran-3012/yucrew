import { expect, test } from "@playwright/test";

for (const locale of ["en", "vi"] as const) {
  test(`outside packages fit on approval and request at 375px (${locale})`, async ({ page }) => {
    await page.setViewportSize({ width: 375, height: 812 });
    await page.addInitScript((value) => localStorage.setItem("aegisflow.locale", value), locale);
    await page.goto("/approvals/AP-PLAN-1");
    await page.evaluate(() => localStorage.setItem("aegisflow-studio-fixture", "invalid"));
    await page.reload();
    await expect(
      page.getByRole("button", { name: locale === "en" ? "Approve plan v2" : "Duyệt kế hoạch v2" }),
    ).toBeVisible();
    await page.evaluate(() => {
      const key = "aegisflow-studio-fixture";
      const stored = JSON.parse(localStorage.getItem(key)!);
      const project = stored.projects.find(
        (item: { projectId: string }) => item.projectId === "fixture-workspace",
      );
      const gate = project.gates.find((item: { gateRunId: string }) => item.gateRunId === "AP-PLAN-1");
      const request = project.requests.find(
        (item: { data: { request_id: string } }) => item.data.request_id === gate.requestId,
      );
      const plan = request.plans.find(
        (item: { data: { digest: string } }) => item.data.digest === gate.digest,
      );
      plan.data.outside_library = [
        { name: "a".repeat(190), ecosystem: "npm", purpose: "p".repeat(490), reason: "r".repeat(990) },
      ];
      const artifact = project.artifacts.find(
        (item: { data: { id: string } }) => item.data.id === plan.artifactId,
      );
      artifact.content.value.outside_library = plan.data.outside_library;
      localStorage.setItem(key, JSON.stringify(stored));
    });
    await page.reload();
    const heading = locale === "en" ? "Outside the Library" : "Ngoài Library";
    const warning =
      locale === "en"
        ? "Agents have no rules or checks for these packages."
        : "Agent chưa có quy tắc hoặc kiểm tra cho các gói này.";
    await expect(page.getByRole("heading", { name: heading })).toBeVisible();
    await expect(page.getByText(warning)).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await page
      .getByRole("tab", { name: locale === "en" ? "Tasks and dependencies" : "Công việc và phụ thuộc" })
      .click();
    await expect(page.getByRole("heading", { name: heading })).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await page.goto("/requests/REQ-071");
    await expect(page.getByRole("heading", { name: heading })).toBeVisible();
    await expect(page.getByText("a".repeat(190), { exact: true })).toBeVisible();
    await expect(page.getByText("p".repeat(490), { exact: true })).toBeVisible();
    await expect(page.getByText("r".repeat(990), { exact: true })).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  });
}
