import { request } from "@playwright/test";
import { expect, test } from "./support";

async function fault(kind: string) {
  const port = process.env.E2E_API_PORT ?? "18100";
  const api = await request.newContext({ baseURL: `http://127.0.0.1:${port}` });
  try {
    expect((await api.post("/__test__/fault", { data: { kind } })).ok()).toBeTruthy();
  } finally {
    await api.dispose();
  }
}

test("CLI check opens confirmation, closes back to its trigger, and fits narrow screens", async ({
  page,
  password,
}) => {
  await page.goto("/login");
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page).toHaveURL(/\/overview/);
  await page.goto("/workspace/runtime");
  await page.getByRole("tab", { name: /CLI and scheduling/ }).click();
  await expect(page.getByRole("heading", { name: "Claude Code · Linux" })).toBeVisible();
  for (const width of [360, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth),
    ).toBe(true);
  }
  const check = page.getByRole("button", { name: "Check", exact: true }).first();
  await check.click();
  const dialog = page.getByRole("dialog", { name: "Run CLI check?" });
  await expect(dialog).toBeVisible();
  await dialog.getByRole("button", { name: "Cancel" }).click();
  await expect(dialog).toBeHidden();
  await expect(check).toBeFocused();
});

test("owner reviews every certification case, accepts the exception and terms, then toggles Codex", async ({
  page,
  password,
}) => {
  await fault("cli_report_ready");
  await page.goto("/login");
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page).toHaveURL(/\/overview/);
  await page.goto("/workspace/runtime");
  await page.getByRole("tab", { name: /CLI and scheduling/ }).click();
  // The innermost box that holds both the title and the switch is the card.
  const card = page
    .locator("div")
    .filter({ has: page.getByRole("heading", { name: "Codex · Linux", exact: true }) })
    .filter({ has: page.getByRole("button", { name: /^(Enable|Turn off) Codex$/ }) })
    .last();
  await expect(card).toContainText("14/14 cases passed");
  await expect(card.getByText("Network uses the allowed proxy only")).toBeVisible();
  await expect(card.getByText("Exception:", { exact: false })).toBeVisible();
  const enable = card.getByRole("button", { name: "Enable Codex", exact: true });
  await expect(enable).toBeDisabled();
  const exception = card.getByLabel(/Exception:/);
  await exception.check();
  await card.getByLabel("I have read the current terms and confirmed my use.").check();
  await expect(enable).toBeEnabled();
  await enable.click();
  await page.getByRole("dialog").getByRole("button", { name: "Confirm", exact: true }).click();
  await expect(card.getByText("On", { exact: true })).toBeVisible();
  const disable = card.getByRole("button", { name: "Turn off Codex", exact: true });
  await disable.click();
  await page.getByRole("dialog").getByRole("button", { name: "Confirm", exact: true }).click();
  await expect(card.getByText("Off", { exact: true })).toBeVisible();
});
