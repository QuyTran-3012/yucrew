import { expect, test } from "@playwright/test";
for (const locale of ["en", "vi"] as const) {
  test(`reviews plan and preserves stale comments across tabs (${locale})`, async ({ page, context }) => {
    await context.addInitScript((value) => localStorage.setItem("aegisflow.locale", value), locale);
    await page.goto("/approvals/AP-PLAN-1");
    const comment = page.getByLabel(locale === "en" ? "Comment" : "Nhận xét", { exact: true });
    await comment.fill("Keep my review");
    const other = await context.newPage();
    await other.goto("/approvals/AP-PLAN-1");
    await other
      .getByRole("button", { name: locale === "en" ? "Approve plan v2" : "Duyệt kế hoạch v2", exact: true })
      .dblclick();
    await expect(
      other.getByText(locale === "en" ? "Decision recorded" : "Đã ghi nhận quyết định", { exact: true }),
    ).toBeVisible();
    const latest = page.getByRole("button", {
      name: locale === "en" ? "Review latest version" : "Xem phiên bản mới nhất",
      exact: true,
    });
    await expect(latest).toBeVisible();
    await expect(comment).toHaveValue("Keep my review");
    await expect(
      page.getByRole("button", {
        name: locale === "en" ? "Approve plan v2" : "Duyệt kế hoạch v2",
        exact: true,
      }),
    ).toBeDisabled();
    await expect(
      page.getByRole("region", { name: locale === "en" ? "What changed" : "Những điểm đã đổi", exact: true }),
    ).toBeFocused();
    await latest.click();
    await expect(
      page.getByRole("button", { name: locale === "en" ? "Request changes" : "Yêu cầu sửa", exact: true }),
    ).toHaveCount(0);
  });
  test(`locks a close dialog when another tab decides (${locale})`, async ({ page, context }) => {
    await context.addInitScript((value) => localStorage.setItem("aegisflow.locale", value), locale);
    await page.goto("/approvals/AP-PR-1");
    await page
      .getByRole("button", { name: locale === "en" ? "Close PR" : "Đóng đề xuất hợp nhất", exact: true })
      .click();
    const dialog = page.getByRole("dialog");
    await dialog
      .getByLabel(locale === "en" ? "Reason for closing" : "Lý do đóng", { exact: true })
      .fill("Keep my reason");
    const other = await context.newPage();
    await other.goto("/approvals/AP-PR-1");
    await other
      .getByRole("button", {
        name: locale === "en" ? "Approve PR #75" : "Duyệt đề xuất hợp nhất #75",
        exact: true,
      })
      .click();
    await expect(
      dialog.getByRole("button", {
        name: locale === "en" ? "Close PR" : "Đóng đề xuất hợp nhất",
        exact: true,
      }),
    ).toBeDisabled();
    await expect(
      dialog.getByLabel(locale === "en" ? "Reason for closing" : "Lý do đóng", { exact: true }),
    ).toHaveValue("Keep my reason");
  });
}
test("blocker links focus the exact finding and diff remains literal", async ({ page }) => {
  await page.goto("/approvals");
  await page.getByRole("link", { name: /PR · REQ-073 #73/ }).click();
  await page.getByRole("link", { name: "Resolve blocking security findings.", exact: true }).click();
  await expect(page.locator("#security-finding-0")).toBeFocused();
  await page.goto("/approvals/AP-PR-1");
  await page.getByRole("tab", { name: "Changes" }).click();
  await expect(
    page.getByText("src/notes/<img src=x onerror=alert(1)>.tsx", { exact: true }).first(),
  ).toBeVisible();
  await expect(page.locator('img[src="x"]')).toHaveCount(0);
  await page.getByRole("tab", { name: /Overview/ }).click();
  await expect(page.getByRole("heading", { name: "Pull request", exact: true })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth)).toBe(false);
});
