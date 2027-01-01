import { request } from "@playwright/test";
import { expect, test } from "./support";

async function fault(kind: string) {
  const port = process.env.E2E_API_PORT ?? "18100";
  const api = await request.newContext({ baseURL: `http://127.0.0.1:${port}` });
  try {
    const response = await api.post("/__test__/fault", { data: { kind } });
    expect(response.ok()).toBeTruthy();
  } finally {
    await api.dispose();
  }
}

test.afterEach(async () => {
  const port = process.env.E2E_API_PORT ?? "18100";
  const api = await request.newContext({ baseURL: `http://127.0.0.1:${port}` });
  try {
    const response = await api.post("/__test__/reset");
    expect(response.ok()).toBeTruthy();
  } finally {
    await api.dispose();
  }
});

test("owner confirms a backup and sees the command finish", async ({ page, password }) => {
  test.setTimeout(120_000);
  await fault("system_managed");
  await page.addInitScript(() => localStorage.setItem("aegisflow.locale", "en"));
  await page.goto("/login");
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page).toHaveURL(/\/overview/);
  // Đợi timer ghi lượt đầu: trước đó máy chủ từ chối lệnh sao lưu.
  await expect
    .poll(async () => (await (await page.request.get("/api/v1/system")).json()).storage?.freeBytes, {
      timeout: 45_000,
    })
    .toEqual(expect.any(Number));
  await page.goto("/admin/system");
  await expect(page.getByRole("heading", { name: "Backups" })).toBeVisible();
  const backups = page.locator("section").filter({ has: page.getByRole("heading", { name: "Backups" }) });
  await expect(backups.getByText("No backups yet.")).toBeVisible();
  const trigger = page.getByRole("button", { name: "Back up now" });
  await expect(trigger).toBeEnabled();
  await trigger.click();
  await expect(page.getByRole("dialog")).toContainText("Create a backup and verify it");
  const response = page.waitForResponse(
    (item) => item.url().endsWith("/system/backups") && item.request().method() === "POST",
  );
  await page.getByRole("dialog").getByRole("button", { name: "Back up now" }).click();
  const answer = await response;
  expect(answer.ok(), await answer.text()).toBeTruthy();
  await expect(page.getByText("Backup in progress")).toBeVisible();
  await expect(page.getByText("Backup completed and verification passed.")).toBeVisible({ timeout: 120_000 });
  const row = backups
    .locator("div.grid")
    .filter({ has: page.getByText("Passed", { exact: true }) })
    .first();
  await expect(row.getByText("Passed", { exact: true })).toBeVisible();
  await expect(row.getByText(/(?:B|KB|MB|GB)/)).toBeVisible();
  await expect(page.getByRole("button", { name: "Resume services", exact: true })).toHaveCount(0);
  for (const width of [360, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(
      0,
    );
  }
});

test("owner reviews a restored installation and resumes services", async ({ page, password }) => {
  await fault("system_restored");
  await page.addInitScript(() => localStorage.setItem("aegisflow.locale", "en"));
  await page.goto("/login");
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page).toHaveURL(/\/overview/);
  await page.goto("/admin/system");
  await expect(
    page.getByRole("heading", { name: "After restore: services are waiting in read-only mode" }),
  ).toBeVisible();
  const resume = page.getByRole("button", { name: "Resume services", exact: true });
  await expect(resume).toBeDisabled();
  for (const label of [
    "Review restored projects, requests and data.",
    "Reconcile GitHub pull requests and commits before continuing.",
    "Sign in or re-enter account keys and run Check again.",
  ]) {
    await page.getByLabel(label).check();
  }
  await expect(resume).toBeEnabled();
  await resume.click();
  await page.getByRole("dialog").getByRole("button", { name: "Confirm resume", exact: true }).click();
  await expect(page.getByText("Services resumed.", { exact: true })).toBeVisible();
  await expect(
    page.getByRole("heading", { name: "After restore: services are waiting in read-only mode" }),
  ).toHaveCount(0);
});
