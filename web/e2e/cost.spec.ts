import { expect, test } from "@playwright/test";

test("opens cost, preserves filters, and follows a request to its run", async ({ page }) => {
  await page.goto("/overview");
  await page.getByRole("link", { name: "Cost", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Cost", exact: true })).toBeVisible();
  await page.getByLabel("Group by").selectOption("request");
  await page.getByLabel("Range").selectOption("all");
  await page.reload();
  await expect(page.getByLabel("Group by")).toHaveValue("request");
  await expect(page.getByLabel("Range")).toHaveValue("all");
  await page.locator("tbody a").first().click();
  await expect(page).toHaveURL(/\/runs\//);
});

test("reconciles seeded requests using both dialogs", async ({ page }) => {
  await page.addInitScript(() => {
    if (!localStorage.getItem("aegisflow-studio-fixture"))
      localStorage.setItem("aegisflow-studio-fixture", "invalid");
  });
  await page.goto("/overview");
  await expect(page.getByRole("heading", { name: "Overview" })).toBeVisible();
  await page.waitForFunction(
    () => localStorage.getItem("aegisflow-studio-fixture")?.startsWith("{") ?? false,
  );
  await page.evaluate(() => {
    const key = "aegisflow-studio-fixture";
    const data = JSON.parse(localStorage.getItem(key)!);
    for (const item of data.projects[0].attempts) item.pendingTokens = null;
    const attempts = data.projects[0].attempts.filter(
      (attempt: { endedAt: string | null }) => attempt.endedAt,
    );
    for (const attempt of attempts.slice(0, 2)) {
      attempt.pendingTokens = 123;
      attempt.reservedTokens = 123;
    }
    localStorage.setItem(key, JSON.stringify(data));
  });
  // Do not reset the edited fixture on navigation.
  await page.goto("/cost");
  await page.getByRole("tab", { name: /Reconciliation/ }).click();
  const section = page
    .locator("section")
    .filter({ has: page.getByRole("heading", { name: "Waiting for reconciliation" }) });
  await expect(section.getByRole("button", { name: "Enter actual tokens" })).toHaveCount(2);
  await section.getByRole("button", { name: "Enter actual tokens" }).first().click();
  await page.getByRole("spinbutton", { name: "Actual tokens" }).fill("42");
  await page.getByRole("dialog").getByRole("button", { name: "Save" }).click();
  await expect(section.getByRole("button", { name: "Accept held amount" })).toHaveCount(1);
  await section.getByRole("button", { name: "Accept held amount" }).click();
  await expect(page.getByRole("dialog")).toContainText("The held tokens will count as used");
  await page.getByRole("button", { name: "Confirm" }).click();
  await expect(page.getByRole("heading", { name: "Waiting for reconciliation" })).toHaveCount(0);
});
