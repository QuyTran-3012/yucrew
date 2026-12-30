import { request } from "@playwright/test";
import { expect, test } from "./support";

test("owner previews and saves a skill draft on mobile", async ({ page, password }) => {
  const port = process.env.E2E_API_PORT ?? "18100";
  const api = await request.newContext({ baseURL: `http://127.0.0.1:${port}` });
  try {
    expect((await api.post("/__test__/fault", { data: { kind: "skill_ready" } })).ok()).toBeTruthy();
  } finally {
    await api.dispose();
  }
  await page.setViewportSize({ width: 375, height: 900 });
  await page.addInitScript(() => localStorage.setItem("aegisflow.locale", "en"));
  await page.goto("/login");
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page).toHaveURL(/\/overview/);
  await page.goto("/workspace/skills");
  await expect(page.getByText("Useful guidance for tests.").first()).toBeVisible();
  await page.getByRole("button", { name: "Select every AI stage" }).click();
  await expect(page.getByText(/Selected stages have room/)).toBeVisible();
  await page.getByRole("button", { name: "Save as draft, approve later" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Save" }).click();
  await expect(page.getByText(/Draft created/)).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
});

test("community lookup is optional on a mobile ticket", async ({ page, password }) => {
  const port = process.env.E2E_API_PORT ?? "18100";
  const api = await request.newContext({ baseURL: `http://127.0.0.1:${port}` });
  try {
    expect((await api.post("/__test__/fault", { data: { kind: "skill_ready" } })).ok()).toBeTruthy();
  } finally {
    await api.dispose();
  }
  await page.setViewportSize({ width: 375, height: 900 });
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.addInitScript(() => localStorage.setItem("aegisflow.locale", "en"));
  await page.goto("/login");
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page).toHaveURL(/\/overview/);
  await page.goto("/workspace/skills");
  await expect(page.getByText("Posts of the last 30 days, not checked by YuCrew")).toBeVisible();
  const submitted = page.waitForResponse(
    (response) => response.url().endsWith("/community") && response.request().method() === "POST",
  );
  await page.getByRole("button", { name: "What people say" }).click();
  expect((await submitted).status()).toBe(202);
  await expect(page.getByText("Useful guidance for tests.").first()).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
});
