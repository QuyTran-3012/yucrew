import { advanceToGate, createRequest, expect, test } from "./support/review";

test("small change revises plan and merges after reload", async ({ page }) => {
  await createRequest(page, "Review flow small change", "Small change");
  await page.getByRole("link", { name: "View pending approval" }).click();
  await page.getByLabel("Comment", { exact: true }).fill("Please clarify the acceptance criteria");
  await page.getByRole("button", { name: "Request changes" }).click();
  await expect(page.getByText("Decision recorded", { exact: true })).toBeVisible();
  await page.getByRole("link", { name: "Review next pending approval" }).click();
  await expect(page.getByRole("region", { name: "What changed" })).toBeVisible();
  await page.getByRole("button", { name: /Approve plan v/ }).click();
  await expect(page.getByText("Decision recorded", { exact: true })).toBeVisible();
  await page.getByRole("link", { name: "View run trace" }).click();
  await expect(page).toHaveURL(/\/runs\/REQ-/);
  await page.reload();
  await advanceToGate(page);
  await page.getByRole("link", { name: "Waiting for approval · Review the waiting gate" }).click();
  await page.getByRole("button", { name: /Approve PR #/ }).click();
  await expect(page.getByText("Approved, waiting for GitHub")).toBeVisible();
  await expect(page.getByText("Merged with receipt")).toHaveCount(0);
  const approvalUrl = page.url();
  await page.getByRole("link", { name: "View run trace" }).click();
  await page.getByRole("button", { name: "Simulate next step" }).click();
  await expect(page.getByRole("button", { name: "Simulate next step" })).toHaveCount(0);
  await page.goto(approvalUrl);
  await expect(page.getByText("Merged with receipt").first()).toBeVisible();
});

test("stale tab preserves comment and double click records one decision", async ({ page, context }) => {
  await page.goto("/approvals/AP-PLAN-1");
  const comment = page.getByLabel("Comment", { exact: true });
  await comment.fill("Keep this review comment");
  const other = await context.newPage();
  await other.goto("/approvals/AP-PLAN-1");
  await other.getByRole("button", { name: "Approve plan v2" }).dblclick();
  await expect(other.getByText("Decision recorded", { exact: true })).toBeVisible();
  await expect(
    page.getByText("The version changed. Review the latest evidence before deciding."),
  ).toBeVisible();
  await expect(page.getByRole("button", { name: "Approve plan v2" })).toBeDisabled();
  await expect(comment).toHaveValue("Keep this review comment");
  await other.getByRole("link", { name: "View run trace" }).click();
  await other.goto("/requests/REQ-071");
  const history = other.getByRole("heading", { name: "Approvals history" }).locator("..");
  await expect(
    history.getByRole("listitem").filter({ hasText: "Revision 2" }).filter({ hasText: "Approved" }),
  ).toHaveCount(1);
});

test("damaged fixture storage resets the sample with a notice", async ({ page }) => {
  await page.goto("/overview");
  await expect(page.getByRole("link", { name: /REQ-071/ }).first()).toBeVisible();
  await page.evaluate(() => localStorage.setItem("aegisflow-studio-fixture", "{broken"));
  await page.reload();
  await expect(page.getByRole("heading", { name: "Overview" })).toBeVisible();
  await expect(page.getByText(/sample.*reset/i)).toBeVisible();
});
