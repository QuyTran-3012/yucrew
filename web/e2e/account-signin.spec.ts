import { expect, test } from "@playwright/test";

test("chooses methods on localhost and offers browser after cancellation", async ({ page, baseURL }) => {
  const url = new URL("/workspace/runtime", baseURL);
  url.hostname = "localhost";
  await page.goto(url.toString());
  await page.getByRole("tab", { name: "Accounts" }).click();
  await page.getByRole("button", { name: "Add account" }).click();
  await page.getByRole("button", { name: /Sign in with a ChatGPT plan/ }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByRole("radio", { name: /Browser on this machine/ })).toBeChecked();
  await dialog.getByRole("radio", { name: /Device code/ }).check();
  await dialog.getByLabel("Name", { exact: true }).fill("Browser test");
  const terms = dialog.getByRole("checkbox");
  if (await terms.count()) await terms.check();
  await dialog.getByRole("button", { name: "Start sign-in" }).click();
  await dialog.getByRole("button", { name: "Cancel sign-in" }).click();
  await dialog.getByRole("button", { name: "Try browser" }).click();
  await expect(dialog.getByRole("radio", { name: /Browser on this machine/ })).toBeChecked();
});

test("Claude browser shows no code box", async ({ page }) => {
  await page.goto("/workspace/runtime");
  await page.getByRole("tab", { name: "Accounts" }).click();
  await page.getByRole("button", { name: "Add account" }).click();
  await page.getByRole("button", { name: /Sign in with a Claude plan/ }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByRole("radio", { name: /Paste code/ })).toBeVisible();
  await dialog.getByRole("radio", { name: /Browser on this machine/ }).check();
  await dialog.getByLabel("Name", { exact: true }).fill("Claude browser");
  const terms = dialog.getByRole("checkbox");
  if (await terms.count()) await terms.check();
  await dialog.getByRole("button", { name: "Start sign-in" }).click();
  await expect(dialog.getByRole("link", { name: "Open" })).toBeVisible();
  await expect(dialog.getByLabel("Code from the Claude page")).toHaveCount(0);
});
