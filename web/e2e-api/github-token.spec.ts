import { randomUUID } from "node:crypto";
import { expect, test } from "./support";

test("checks, replaces and removes a repository token without exposing it at 375 px", async ({
  page,
  password,
}) => {
  test.setTimeout(90000);
  await page.setViewportSize({ width: 375, height: 812 });
  await page.goto("/login");
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page).toHaveURL(/\/overview/);
  await page.goto("/workspace/repositories");
  await page.getByRole("link", { name: "Manage Notes", exact: true }).click();
  const field = page.getByLabel("GitHub token", { exact: true });
  await expect(field).toHaveAttribute("autocomplete", "off");
  await expect(page.getByText("Simulation mode: no request is sent to GitHub.")).toBeVisible();
  const secret = ["github", "pat", randomUUID().replaceAll("-", "")].join("_");
  await field.fill(secret);
  await field.press("Enter");
  await expect(field).toHaveValue("");
  await expect(page.getByText("Token stored", { exact: true })).toBeVisible({ timeout: 20000 });
  const status = await page.request.get(
    "/api/v1/projects/fixture-workspace/github-token-status?profileRef=github-delivery",
  );
  expect(status.ok()).toBeTruthy();
  const payload = await status.text();
  const leaked = payload.includes(secret) || (await page.locator("body").innerText()).includes(secret);
  expect(leaked).toBe(false);
  await field.fill("wrong-shape");
  await page.getByRole("button", { name: "Replace token", exact: true }).click();
  await expect(field).toHaveValue("");
  await expect(page.getByText("The token format is not valid.")).toBeVisible({ timeout: 20000 });
  await expect(page.getByText("Token stored", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Remove token", exact: true }).click();
  await page.getByRole("button", { name: "Confirm removal", exact: true }).click();
  await expect(page.getByText("Token not stored", { exact: true })).toBeVisible({ timeout: 20000 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
});
