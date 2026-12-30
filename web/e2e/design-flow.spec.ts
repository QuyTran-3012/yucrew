import { advanceToGate, createRequest, expect, test } from "./support/review";

test("UI feature revises design and reaches browser QA and PR", async ({ page }) => {
  await createRequest(page, "Review UI feature", "UI feature");
  await page.getByRole("link", { name: "View trace" }).click();
  await advanceToGate(page);
  await page.getByRole("link", { name: "Waiting for approval · Review the waiting gate" }).click();
  await page.getByRole("button", { name: /Approve plan v/ }).click();
  await page.getByRole("link", { name: "View run trace" }).click();
  await advanceToGate(page);
  await page.getByRole("link", { name: "Waiting for approval · Review the waiting gate" }).click();
  await page.getByLabel("Comment", { exact: true }).fill("Please refine the design");
  await page.getByRole("button", { name: "Request changes" }).click();
  await expect(page.getByText("Decision recorded", { exact: true })).toBeVisible();
  await page.getByRole("link", { name: "View run trace" }).click();
  await advanceToGate(page);
  await page.getByRole("link", { name: "Waiting for approval · Review the waiting gate" }).click();
  await expect(page.getByRole("region", { name: "What changed" })).toBeVisible();
  await page.getByRole("button", { name: /Approve design v/ }).click();
  await page.getByRole("link", { name: "View run trace" }).click();
  await advanceToGate(page);
  await expect(page.getByText("Browser QA", { exact: true }).first()).toBeVisible();
  await page.getByRole("link", { name: "Waiting for approval · Review the waiting gate" }).click();
  await expect(page.getByRole("button", { name: /Approve PR #/ })).toBeVisible();
});

test("approved baseline skips design while retaining browser QA", async ({ page }) => {
  await createRequest(page, "Review baseline feature", "UI feature", true);
  await page.getByRole("link", { name: "View trace" }).click();
  await advanceToGate(page);
  await page.getByRole("link", { name: "Waiting for approval · Review the waiting gate" }).click();
  await page.getByRole("button", { name: /Approve plan v/ }).click();
  await page.getByRole("link", { name: "View run trace" }).click();
  await advanceToGate(page);
  await expect(page.getByText("The approved baseline is reused.").first()).toBeVisible();
  await expect(page.getByText("Browser QA", { exact: true }).first()).toBeVisible();
  await page.getByRole("link", { name: "Waiting for approval · Review the waiting gate" }).click();
  await expect(page.getByRole("button", { name: /Approve PR #/ })).toBeVisible();
});

test("close a simulated PR with a reason", async ({ page }) => {
  await page.goto("/approvals/AP-PR-1");
  await page.getByRole("button", { name: "Close PR", exact: true }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("Reason for closing").fill("The proposed change is no longer needed");
  await dialog.getByRole("button", { name: "Close PR", exact: true }).click();
  await expect(page.getByText("PR closure recorded")).toBeVisible();
  await page.goto("/requests/REQ-075");
  await expect(page.getByText("Cancelled", { exact: true })).toBeVisible();
});
