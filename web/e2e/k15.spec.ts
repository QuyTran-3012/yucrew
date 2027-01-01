import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

test("compares profiles and validates domains on a phone", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/projects/new");
  await page.getByRole("button", { name: /Create a new repository|Tạo repository mới/ }).click();
  await page.getByLabel("Project name").fill("Demo");
  await page.getByLabel("Package name").fill("demo");
  await page.getByRole("button", { name: "Preview", exact: true }).click();
  await expect(page.getByText(/nothing was created/)).toBeVisible();
  await page.getByRole("button", { name: "Keep this preview to compare" }).click();
  await page.getByRole("radio", { name: /^P2/ }).check();
  await page.getByLabel("Integrations", { exact: true }).fill("Mail");
  await page.getByRole("button", { name: "Preview", exact: true }).click();
  await expect(page.getByText(/small letters/)).toBeVisible();
  await page.getByRole("button", { name: /Switch to Vietnamese/ }).click();
  await expect(page.getByText(/chữ thường/)).toBeVisible();
  await page.getByRole("button", { name: /Chuyển sang tiếng Anh/ }).click();
  await page.getByLabel("Integrations", { exact: true }).fill("mail");
  await page.getByRole("button", { name: "Add", exact: true }).click();
  await page.getByRole("button", { name: "Preview", exact: true }).click();
  await page.getByRole("tab", { name: "Files" }).focus();
  await page.keyboard.press("End");
  await expect(page.getByRole("tab", { name: "Comparison" })).toBeFocused();
  await expect(page.getByText("src/adapters/mail/index.ts", { exact: true })).toBeVisible();
  await page.getByRole("radio", { name: /^P3/ }).check();
  await page.getByRole("button", { name: "Preview", exact: true }).click();
  await expect(page.getByText("Add at least one domain.")).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});
test("shows that repository creation is disabled after preview", async ({ page }) => {
  await page.goto("/projects/new");
  await page.getByRole("button", { name: /Create a new repository|Tạo repository mới/ }).click();
  await page.getByLabel("Project name").fill("Demo");
  await page.getByLabel("Package name").fill("demo");
  await page.getByRole("button", { name: "Preview", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Create repository" })).toBeVisible();
  await expect(page.getByText("Repository creation is switched off on this server.")).toBeVisible();
  await expect(page.getByLabel("Owner", { exact: true })).toHaveCount(0);
});

test("creates, reloads and follows a fixture intent with the keyboard", async ({ page }) => {
  await page.goto("/projects/new?scenario=pending");
  await page.getByRole("button", { name: /Create a new repository|Tạo repository mới/ }).click();
  await page.getByLabel("Project name").fill("Demo");
  await page.getByLabel("Package name").fill("demo");
  await page.getByRole("button", { name: "Preview", exact: true }).focus();
  await page.keyboard.press("Enter");
  const owner = page.getByLabel("Owner", { exact: true });
  await owner.focus();
  await page.keyboard.type("example");
  await page.getByRole("button", { name: "Check", exact: true }).focus();
  await page.keyboard.press("Enter");
  const box = page.getByRole("checkbox", { name: /Create the private repository/ });
  await box.focus();
  await page.keyboard.press("Space");
  await page.getByRole("button", { name: "Create repository", exact: true }).focus();
  await page.keyboard.press("Enter");
  const heading = page.getByRole("heading", { name: "Repository creation status" });
  await expect(heading).toBeFocused();
  await expect(page.getByLabel("Project name")).toHaveCount(0);
  await page.reload();
  await expect(page.getByText("Agreed", { exact: true })).toBeVisible();
  await page.evaluate(() => {
    const key = "aegisflow-bootstrap-intents";
    const data = JSON.parse(localStorage.getItem(key)!);
    const id = new URL(location.href).searchParams.get("intent")!;
    data.intents[id].status = "active";
    localStorage.setItem(key, JSON.stringify(data));
  });
  await expect(page.getByText("Running", { exact: true })).toBeVisible({ timeout: 10000 });
  await page.evaluate(() => {
    const key = "aegisflow-bootstrap-intents";
    const data = JSON.parse(localStorage.getItem(key)!);
    const id = new URL(location.href).searchParams.get("intent")!;
    data.intents[id].status = "done";
    localStorage.setItem(key, JSON.stringify(data));
  });
  await expect(page.getByText("Done", { exact: true })).toBeVisible({ timeout: 10000 });
  await page.getByRole("button", { name: "Start another" }).focus();
  await page.keyboard.press("Enter");
  expect(new URL(page.url()).searchParams.has("intent")).toBe(false);
});

test("refuses an invalid target", async ({ page }) => {
  await page.goto("/projects/new?scenario=pending");
  await page.getByRole("button", { name: /Create a new repository|Tạo repository mới/ }).click();
  await page.getByLabel("Project name").fill("Demo");
  await page.getByLabel("Package name").fill("demo");
  await page.getByRole("button", { name: "Preview", exact: true }).click();
  await page.getByLabel("Owner", { exact: true }).fill("example");
  await page.getByLabel("Repository name").fill(".git");
  await page.getByRole("button", { name: "Check", exact: true }).click();
  await expect(page.getByText("Check the owner, repository name and branch.")).toBeVisible();
});

for (const width of [1440, 390])
  for (const language of ["en", "vi"] as const)
    for (const colorScheme of ["light", "dark"] as const) {
      test(`public result and status ${width} ${language} ${colorScheme}`, async ({ page }, info) => {
        await page.setViewportSize({ width, height: 900 });
        await page.emulateMedia({ colorScheme });
        await page.goto("/projects/new?scenario=pending");
        await page.getByRole("button", { name: /Create a new repository|Tạo repository mới/ }).click();
        if (language === "vi") await page.getByRole("button", { name: /Switch to Vietnamese/ }).click();
        const vi = language === "vi";
        await page.getByLabel(vi ? "Tên dự án" : "Project name", { exact: true }).fill("Demo");
        await page.getByLabel(vi ? "Tên gói" : "Package name", { exact: true }).fill("demo");
        await page.getByRole("button", { name: vi ? "Xem trước" : "Preview", exact: true }).click();
        await page.getByLabel(vi ? "Chủ sở hữu" : "Owner", { exact: true }).fill("example");
        await page.getByRole("radio", { name: vi ? /Công khai/ : /Public/ }).check();
        await page.getByRole("button", { name: vi ? "Kiểm tra" : "Check", exact: true }).click();
        await expect(page.getByRole("checkbox")).toBeVisible();
        await page.screenshot({
          path: info.outputPath(`checked-${width}-${language}-${colorScheme}.png`),
          fullPage: true,
        });
        expect(
          (await new AxeBuilder({ page }).analyze()).violations.filter(
            (v) => v.impact === "serious" || v.impact === "critical",
          ),
        ).toEqual([]);
        await page.getByRole("checkbox").check();
        await page
          .getByRole("button", { name: vi ? "Tạo kho lưu trữ" : "Create repository", exact: true })
          .click();
        await expect(
          page.getByRole("heading", { name: vi ? "Trạng thái tạo kho" : "Repository creation status" }),
        ).toBeVisible();
        for (const status of ["active", "stopped"] as const) {
          await page.evaluate((status) => {
            const key = "aegisflow-bootstrap-intents";
            const data = JSON.parse(localStorage.getItem(key)!);
            const id = new URL(location.href).searchParams.get("intent")!;
            data.intents[id].status = status;
            data.intents[id].stopCode = status === "stopped" ? "seed_conflict" : null;
            localStorage.setItem(key, JSON.stringify(data));
          }, status);
          await page.reload();
          await expect(
            page.getByText(
              status === "active" ? (vi ? "Đang thực hiện" : "Running") : vi ? "Đã dừng" : "Stopped",
              { exact: true },
            ),
          ).toBeVisible();
          await page.screenshot({
            path: info.outputPath(`${status}-${width}-${language}-${colorScheme}.png`),
            fullPage: true,
          });
          expect(
            (await new AxeBuilder({ page }).analyze()).violations.filter(
              (v) => v.impact === "serious" || v.impact === "critical",
            ),
          ).toEqual([]);
        }
      });
    }

/** Đóng vai worker: sửa trạng thái trong kho dữ liệu mẫu. */
async function server(page: Page, change: { status?: string; baseMoved?: boolean } | "created") {
  await page.evaluate((change) => {
    const linked = change !== "created";
    const key = linked ? "aegisflow-bootstrap-links" : "aegisflow-bootstrap-intents";
    const data = JSON.parse(localStorage.getItem(key)!);
    if (linked) Object.assign(Object.values(data.links)[0] as object, change);
    else {
      const intent = data.intents[new URL(location.href).searchParams.get("intent")!];
      intent.status = "done";
      intent.repositoryUrl = `https://github.com/${intent.target.owner}/${intent.target.name}`;
      intent.seedCommit = "a".repeat(40);
      for (const op of intent.operations) op.status = "confirmed";
    }
    localStorage.setItem(key, JSON.stringify(data));
  }, change);
}

async function createdRepository(page: Page) {
  await page.goto("/projects/new?scenario=pending");
  await page.getByRole("button", { name: /Create a new repository|Tạo repository mới/ }).click();
  await page.getByLabel("Project name").fill("Demo");
  await page.getByLabel("Package name").fill("demo");
  await page.getByRole("button", { name: "Preview", exact: true }).click();
  await page.getByLabel("Owner", { exact: true }).fill("example");
  await page.getByRole("button", { name: "Check", exact: true }).click();
  await page.getByRole("checkbox").check();
  await page.getByRole("button", { name: "Create repository", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Repository creation status" })).toBeVisible();
  await server(page, "created");
  await page.reload();
}

async function keyboard(page: Page, name: string) {
  const button = page.getByRole("button", { name, exact: true });
  await button.focus();
  await page.keyboard.press("Enter");
}

async function clean(page: Page) {
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
}

for (const width of [1440, 390])
  test(`walks the whole path with the keyboard at ${width}`, async ({ page }, info) => {
    await page.setViewportSize({ width, height: 900 });
    const shot = async (name: string) => {
      const file = `${name}-${width}-${info.project.name}.png`;
      const folder = process.env.K15_SHOTS;
      await page.screenshot({
        path: folder ? `${folder}/${file}` : info.outputPath(file),
        fullPage: true,
        animations: "disabled",
      });
    };
    const steps = page.getByRole("list", { name: "Path to the first request" }).getByRole("listitem");
    await createdRepository(page);
    await expect(steps.nth(2)).toContainText("Needs attention");
    await clean(page);
    await shot("project-missing");
    await keyboard(page, "Create the project");
    await expect(steps.nth(3)).toBeFocused();
    await keyboard(page, "Connect the repository");
    await expect(steps.nth(3)).toContainText("In progress");
    await clean(page);
    await shot("connection-checking");
    await server(page, { status: "registered" });
    await expect(page.getByRole("button", { name: "Clone the repository" })).toBeVisible({ timeout: 10000 });
    await page.reload();
    await keyboard(page, "Clone the repository");
    await expect(steps.nth(3)).toContainText("In progress");
    await server(page, { status: "ready" });
    await expect(steps.nth(4)).toContainText(/nothing is written before you approve it/i, {
      timeout: 10000,
    });
    await clean(page);
    await keyboard(page, "Open the first request");
    const link = page.getByRole("link", { name: /Go to the request REQ-001/ });
    await expect(link).toHaveAttribute("href", /^\/requests\/REQ-001\?project=/);
    await expect(steps.nth(4)).toBeFocused();
    await clean(page);
    await shot("request-opened");
    await link.focus();
    await page.keyboard.press("Enter");
    await expect(page).toHaveURL(/\/requests\/REQ-001/);
  });

test("goes from checking to ready, explains a failure and a moved base", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await createdRepository(page);
  await page.getByRole("button", { name: "Create the project" }).click();
  await page.getByRole("button", { name: "Connect the repository" }).click();
  const steps = page.getByRole("list", { name: "Path to the first request" }).getByRole("listitem");
  await expect(steps.nth(3)).toContainText("In progress");
  await server(page, { status: "ready" });
  await expect(steps.nth(3)).toContainText("Completed", { timeout: 10000 });
  await server(page, { status: "clone_failed" });
  await page.reload();
  await expect(steps.nth(3)).toContainText("Cloning failed");
  await expect(page.getByRole("button", { name: "Try cloning again" })).toBeVisible();
  await clean(page);
  await server(page, { status: "ready", baseMoved: true });
  await page.reload();
  await expect(steps.nth(4)).toContainText("The main branch has changed");
  await expect(page.getByRole("button", { name: "Open the first request" })).toHaveCount(0);
  await clean(page);
});
