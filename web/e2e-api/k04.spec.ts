import AxeBuilder from "@axe-core/playwright";
import { continueWorker, expect, stopWorker, test, workerSilent } from "./support";

test("worker advances a request and recovers its service notice", async ({ page, password }) => {
  test.setTimeout(120000);
  await page.goto("/login");
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).toHaveURL(/\/overview/);
  await page.goto("/requests");
  await page.getByRole("combobox", { name: "Project" }).selectOption({ label: "Notes" });
  await page.getByRole("button", { name: "New request" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("Title", { exact: true }).fill("Worker recovery check");
  await dialog.getByRole("radio", { name: /Small change/ }).check();
  await dialog.getByRole("button", { name: "Create request" }).click();
  await page.getByRole("link", { name: "View pending approval" }).click({ timeout: 40000 });
  await page.getByRole("button", { name: /Approve plan v/ }).click();
  await expect(page.getByText("Decision recorded", { exact: true })).toBeVisible();
  await page.goto("/runs");
  await page.getByRole("link", { name: /Worker recovery check/ }).click();
  const timeline = page.getByRole("list", { name: "Timeline" });
  const gate = timeline.getByRole("listitem").filter({ hasText: "Gate PR" });
  await expect(gate.getByRole("link")).toBeVisible({ timeout: 40000 });
  for (const stage of ["Verify", "Security", "Review"] as const) {
    await expect(timeline.getByRole("listitem").filter({ hasText: stage }).first()).toContainText("Passed");
  }
  await stopWorker();
  try {
    await workerSilent();
    await page.reload();
    const notice = page
      .getByRole("status")
      .filter({ hasText: "The worker is not responding. New steps will wait." });
    await expect(notice).toHaveCount(1);
    await expect(notice).toBeVisible();
    const box = await notice.boundingBox();
    expect(box).not.toBeNull();
    for (const button of await page.getByRole("button").all()) {
      if (!(await button.isVisible())) continue;
      const b = await button.boundingBox();
      if (b && box)
        expect(
          b.x + b.width <= box.x ||
            box.x + box.width <= b.x ||
            b.y + b.height <= box.y ||
            box.y + box.height <= b.y,
        ).toBeTruthy();
    }
    const result = await new AxeBuilder({ page }).analyze();
    expect(result.violations.filter((v) => v.impact === "serious" || v.impact === "critical")).toEqual([]);
  } finally {
    await continueWorker();
  }
  await expect(page.getByText("The worker is not responding. New steps will wait.")).toHaveCount(0, {
    timeout: 40000,
  });
});
