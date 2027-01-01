import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
test.beforeEach(async ({ page }) => {
  await page.route("**/*", (route) => {
    const url = new URL(route.request().url());
    return ["127.0.0.1", "localhost"].includes(url.hostname) ? route.continue() : route.abort();
  });
});
test("register, inspect permissions, clone and fetch with keyboard and retained focus", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", () => errors.push("pageerror"));
  await page.goto("/workspace/repositories");
  const add = page.getByRole("button", { name: "Add repository" });
  await expect(add).toBeEnabled();
  await add.focus();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("dialog")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(add).toBeFocused();
  await page.keyboard.press("Enter");
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("GitHub URL").fill("ssh://git@github.com/Example/Reading-List.git");
  await dialog.getByLabel("Project", { exact: true }).selectOption({ label: "Reading List" });
  await dialog.getByLabel("Profile reference").selectOption("github-delivery");
  await expect(dialog.getByText("Not checked", { exact: true })).toHaveCount(3);
  await dialog.getByRole("button", { name: "Check permissions" }).click();
  await expect(dialog.getByText("Yes", { exact: true })).toHaveCount(3);
  await dialog.getByRole("button", { name: "Confirm registration" }).focus();
  await page.keyboard.press("Enter");
  await expect(dialog).not.toBeVisible();
  await page.getByRole("link", { name: "Manage Reading List", exact: true }).click();
  await expect(page.getByRole("heading", { name: "example/reading-list", exact: true })).toBeVisible();
  await expect(page.getByText("Registered", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Clone repository", exact: true }).click();
  await expect(page.getByText("Cloning", { exact: true })).toBeVisible();
  await expect(page.getByRole("status").filter({ hasText: "Operation pending" }).first()).toBeVisible();
  await page.reload();
  await expect(page.getByText("Cloning", { exact: true })).toBeVisible();
  await expect(page.getByRole("region", { name: "Operation log" }).getByRole("row")).toHaveCount(2);
  await page.getByRole("button", { name: "Check operation result" }).click();
  await expect(page.getByText("Ready", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Fetch remote refs", exact: true }).click();
  await expect(page.getByText("Syncing", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Check operation result" }).click();
  await expect(page.getByText("Ready", { exact: true })).toBeVisible();
  await expect(page.getByText("Outdated — rebuild at the next context boundary")).toBeVisible();
  await expect(page.getByRole("region", { name: "Operation log" }).getByRole("row")).toHaveCount(3);
  await page.context().setOffline(true);
  await page.context().setOffline(false);
  await page.reload();
  await expect(page.getByRole("region", { name: "Operation log" }).getByRole("row")).toHaveCount(3);
  expect(errors).toEqual([]);
});
test("clone failure keeps the binding unavailable until a new clone succeeds; fetch failure retains evidence", async ({
  page,
}) => {
  await page.goto("/workspace/repositories");
  await page.getByRole("link", { name: "Manage Agent Kit", exact: true }).click();
  await page.getByRole("button", { name: "Clone repository", exact: true }).click();
  await expect(page.getByText("Cloning", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Check operation result" }).click();
  await expect(page.getByText("Clone failed", { exact: true }).first()).toBeVisible();
  await expect(page.getByRole("button", { name: "Fetch remote refs" })).toBeDisabled();
  await page.getByRole("button", { name: "Clone repository", exact: true }).click();
  await page.getByRole("button", { name: "Check operation result" }).click();
  await expect(page.getByText("Ready", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Fetch remote refs", exact: true }).click();
  await page.getByRole("button", { name: "Check operation result" }).click();
  await expect(page.getByText("Sync failed", { exact: true }).first()).toBeVisible();
  await page.getByRole("button", { name: "Fetch remote refs", exact: true }).click();
  await page.getByRole("button", { name: "Check operation result" }).click();
  await expect(page.getByText("Ready", { exact: true })).toBeVisible();
  await expect(page.getByRole("region", { name: "Operation log" }).getByRole("row")).toHaveCount(5);
});
test("stale tabs create one operation and reload or reconnect creates none", async ({ page, context }) => {
  await page.goto("/workspace/repositories/repository-1?project=fixture-workspace");
  await expect(page.getByRole("button", { name: "Fetch remote refs" })).toBeEnabled();
  const other = await context.newPage();
  await other.addInitScript(() => {
    window.addEventListener("storage", (event) => event.stopImmediatePropagation(), true);
  });
  await other.goto("/workspace/repositories/repository-1?project=fixture-workspace");
  await expect(other.getByRole("button", { name: "Fetch remote refs" })).toBeEnabled();
  await page.getByRole("button", { name: "Fetch remote refs" }).click();
  await expect(page.getByText("Syncing", { exact: true })).toBeVisible();
  await expect(other.getByRole("button", { name: "Fetch remote refs" })).toBeEnabled();
  await other.getByRole("button", { name: "Fetch remote refs" }).click();
  await expect(
    other.getByText("This binding changed. Review the latest revision before acting."),
  ).toBeVisible();
  await other.reload();
  await expect(other.getByRole("region", { name: "Operation log" }).getByRole("row")).toHaveCount(2);
  await other.getByRole("button", { name: "Check operation result" }).click();
  await expect(other.getByText("Ready", { exact: true })).toBeVisible();
  await other.reload();
  await expect(other.getByRole("region", { name: "Operation log" }).getByRole("row")).toHaveCount(2);
  await other.close();
});
test("both languages wrap without page overflow and expose focusable table regions", async ({
  page,
}, info) => {
  await page.goto("/workspace/repositories");
  await expect(page.getByRole("link", { name: "Manage Notes", exact: true })).toBeVisible();
  await page.screenshot({ path: info.outputPath("repositories-en.png"), fullPage: true });
  await page.getByRole("button", { name: "VI · Switch to Vietnamese" }).click();
  await expect(page.getByRole("heading", { name: "Kho mã", exact: true }).first()).toBeVisible();
  const region = page.getByRole("region", { name: "Kho mã", exact: true });
  await region.focus();
  await expect(region).toBeFocused();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.screenshot({ path: info.outputPath("repositories-vi.png"), fullPage: true });
  await page.getByRole("link", { name: "Quản lý Notes", exact: true }).click();
  await expect(page.getByText("Đường dẫn bản clone chỉ đọc")).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.screenshot({ path: info.outputPath("repository-detail-vi.png"), fullPage: true });
  await page.getByRole("button", { name: "EN · Chuyển sang tiếng Anh" }).click();
  await page.screenshot({ path: info.outputPath("repository-detail-en.png"), fullPage: true });
  const accessibility = await new AxeBuilder({ page }).analyze();
  expect(accessibility.violations.filter((v) => v.impact === "serious" || v.impact === "critical")).toEqual(
    [],
  );
});

test("GitHub token stays private and supports keyboard removal at 375 px", async ({ page }, info) => {
  await page.setViewportSize({ width: 375, height: 812 });
  await page.goto("/workspace/repositories");
  await page.getByRole("link", { name: "Manage Notes", exact: true }).click();
  const token = page.getByLabel("GitHub token", { exact: true });
  await expect(token).toHaveAttribute("type", "password");
  await expect(token).toHaveAttribute("autocomplete", "off");
  const create = page.getByRole("link", { name: "Create a fine-grained token on GitHub" });
  await expect(create).toHaveAttribute("target", "_blank");
  await expect(page.getByText("Simulation mode: no request is sent to GitHub.")).toBeVisible();
  await token.fill(["github", "pat", "a".repeat(32)].join("_"));
  await token.press("Enter");
  await expect(token).toHaveValue("");
  await expect(page.getByText("Token stored", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Remove token", exact: true }).focus();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("button", { name: "Confirm removal" })).toBeVisible();
  await page.getByRole("button", { name: "Confirm removal" }).focus();
  await page.keyboard.press("Enter");
  await expect(page.getByText("Token not stored", { exact: true })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.getByRole("button", { name: "VI · Switch to Vietnamese" }).click();
  const vietnamese = page.getByLabel("Token GitHub", { exact: true });
  await vietnamese.fill(["github", "pat", "b".repeat(32)].join("_"));
  await page.getByRole("button", { name: "Kiểm tra và lưu", exact: true }).click();
  await expect(vietnamese).toHaveValue("");
  await expect(page.getByText("Đã lưu token", { exact: true })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.screenshot({ path: info.outputPath("github-token-vi-375.png"), fullPage: true });
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
});

test("code graph controls work with keyboard at each viewport", async ({ page }) => {
  for (const width of [390, 1024, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/workspace/repositories/repository-1?project=fixture-workspace");
    const toggle = page.getByRole("switch", { name: "Use code graph" });
    await expect(page.getByRole("heading", { name: "Code graph" })).toBeVisible();
    await toggle.focus();
    await page.keyboard.press("Space");
    await expect(toggle).toHaveAttribute("aria-checked", "false");
    await expect(toggle).toBeFocused();
    await expect(page.getByRole("button", { name: "Rebuild" })).toBeDisabled();
    await page.keyboard.press("Space");
    await expect(toggle).toHaveAttribute("aria-checked", "true");
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  }
});
