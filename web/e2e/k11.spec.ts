import { expect, test } from "@playwright/test";

test("opens and closes a preview on the design gate", async ({ page }) => {
  await page.goto("/approvals/AP-DESIGN-1");
  await page.getByRole("button", { name: "Open preview" }).click();
  await expect(page.getByText("Preview is building.")).toBeVisible();
  const link = page.getByRole("link", { name: "Open the app" });
  await expect(link).toHaveAttribute(
    "href",
    "https://pv-1234567890abcdef.localhost:8444/__aegisflow/open?token=fixture-once",
    { timeout: 10000 },
  );
  await page.getByRole("button", { name: "Close preview" }).click();
  await expect(page.getByText("Preview is closed.")).toBeVisible();
});

test("sends the one-use token to the app once", async ({ page, context }) => {
  const origin = "https://pv-1234567890abcdef.localhost:8444";
  await context.route(`${origin}/**`, (route) =>
    route.fulfill({ contentType: "text/html", body: "<title>app</title>" }),
  );
  await page.goto("/approvals/AP-DESIGN-1");
  await page.getByRole("button", { name: "Open preview" }).click();
  const link = page.getByRole("link", { name: "Open the app" });
  await expect(link).toBeVisible({ timeout: 10000 });
  for (const path of ["/__aegisflow/open?token=fixture-once", "/"]) {
    const asked = context.waitForEvent("request", (request) => request.url().startsWith(origin));
    await link.click();
    expect((await asked).url()).toBe(origin + path);
    await expect(link).toHaveAttribute("href", `${origin}/`);
  }
});

test("explains when previews are off", async ({ page }) => {
  await page.goto("/approvals/AP-PR-1");
  await expect(page.getByText("Preview is disabled on this installation.")).toBeVisible();
});

test("design images enlarge, restore focus and fit a phone", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/approvals/AP-DESIGN-1");
  await page.getByRole("tab", { name: /Images and comments/ }).click();
  const trigger = page.getByRole("button", { name: /Enlarge:/ }).first();
  await trigger.click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(trigger).toBeFocused();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

test("PR browser QA shows approved and current images on a phone", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/approvals/AP-PR-1");
  await page.getByRole("tab", { name: /Checks/ }).click();
  const section = page.locator("#browser-qa");
  await section.locator("summary").first().click();
  await expect(section.getByText("Approved image").first()).toBeVisible();
  await expect(section.getByText("Current image").first()).toBeVisible();
  const images = section.locator("details[open] img");
  await expect(images).toHaveCount(2);
  for (const image of await images.all()) {
    await expect(image).toBeVisible();
    await expect.poll(() => image.evaluate((node: HTMLImageElement) => node.naturalWidth)).toBeGreaterThan(0);
  }
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

test("a comment on a token blocks approval until it is closed", async ({ page }) => {
  await page.goto("/approvals/AP-DESIGN-1");
  await page.getByRole("tab", { name: "Design details" }).click();
  const section = page.locator("#design-comments");
  await page.getByRole("button", { name: "Comment · space.menu", exact: true }).click();
  const text = section.getByLabel("Comment text");
  await expect(text).toBeFocused();
  await expect(section.getByLabel("Object")).toHaveValue("space.menu");
  await text.fill("Use the existing spacing");
  await section.getByRole("button", { name: "Add comment" }).click();
  const thread = section.getByRole("listitem").filter({ hasText: "Use the existing spacing" });
  await expect(thread).toContainText("Still in this version");
  await expect(text).toHaveValue("");
  await expect(page.getByRole("button", { name: "Approve" })).toBeDisabled();
  await page.reload();
  await page.getByRole("tab", { name: /Images and comments/ }).click();
  await expect(thread).toBeVisible();
  await thread.getByRole("button", { name: "Close" }).click();
  await thread.getByLabel("Reason").fill("Fixed in this version");
  await thread.getByRole("button", { name: "Confirm close" }).click();
  await expect(thread.locator("summary")).toBeVisible();
  await expect(page.getByRole("button", { name: "Approve" })).toBeEnabled();
});
