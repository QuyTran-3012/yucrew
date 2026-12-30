import type { Page } from "@playwright/test";
import { expect, test } from "./support";

async function signIn(page: Page, password: string) {
  await page.goto("/login");
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page).toHaveURL(/\/overview/);
}

test("an installation without receipts is not allowed and cannot be activated", async ({
  page,
  password,
}) => {
  test.setTimeout(60000);
  await signIn(page, password);
  await page.goto("/evaluations?tab=release");
  await expect(page.getByRole("heading", { name: "This build may not be used" })).toBeVisible();
  for (const name of ["Dependencies", "Evidence", "Capabilities"]) {
    const card = page.getByRole("region", { name, exact: true });
    const rows = card.locator(":scope > ul > li");
    await expect(rows.first()).toBeVisible();
    // Mỗi dòng có đúng một trạng thái đang hiện, và đó là "chưa đo".
    await expect(rows.getByText("Not measured", { exact: true }).filter({ visible: true })).toHaveCount(
      await rows.count(),
    );
    await expect(card.getByText("Met", { exact: true })).toHaveCount(0);
    await expect(card.getByText("Not met", { exact: true })).toHaveCount(0);
  }
  await expect(
    page.getByRole("region", { name: "Evidence", exact: true }).locator(":scope > ul > li"),
  ).toHaveCount(13);

  await page.goto("/evaluations?tab=versions");
  await expect(page.getByText("No version has been activated yet.")).toBeVisible();
  await expect(page.getByRole("button", { name: /^(Activate|Roll back)$/ })).toHaveCount(0);
  const link = page.getByRole("main").getByRole("link", { name: "Agent Registry" });
  await expect(link).toHaveAttribute("href", "/workspace/agents");
  await link.click();
  await expect(page).toHaveURL(/\/workspace\/agents/);
});
