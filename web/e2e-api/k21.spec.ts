import AxeBuilder from "@axe-core/playwright";
import type { Page } from "@playwright/test";
import { expect, test } from "./support";

const key = ["test", "key", "good", "k21"].join("-");
const finding = "The cost summary is available.";
const written = "The cost summary is available\\."; // Markdown thoát dấu chấm

async function login(page: Page, password: string) {
  await page.goto("/login");
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page).toHaveURL(/\/overview/);
}
async function saveKey(page: Page) {
  await page.goto("/workspace/runtime");
  await page.getByRole("button", { name: "Add account" }).click();
  await page.getByRole("button", { name: /^API key/ }).click();
  const dialog = page.getByRole("dialog", { name: "Add API key" });
  await dialog.getByLabel("Name", { exact: true }).fill("Ask account");
  await dialog.getByLabel("Models to turn on").fill("light-model\nstrong-model");
  await dialog.getByLabel("API key", { exact: true }).fill(key);
  await dialog.getByRole("button", { name: "Check", exact: true }).click();
  await expect(dialog.getByRole("button", { name: "Save account" })).toBeEnabled({ timeout: 30000 });
  await dialog.getByRole("button", { name: "Save account" }).click();
  await expect(dialog).toBeHidden({ timeout: 30000 });
  await page.goto("/workspace/assignments");
  await page.getByRole("button", { name: "Change: Models for Automatic" }).click();
  const models = page.getByRole("dialog", { name: "Models for Automatic" });
  await models.getByLabel("Claude, light work").selectOption({ label: "light-model" });
  await models.getByLabel("Claude, hard work").selectOption({ label: "strong-model" });
  await models.getByRole("button", { name: "Save", exact: true }).click();
  await expect(models).toBeHidden();
}
async function open(page: Page) {
  await page.getByRole("button", { name: "Ask Manager" }).click();
  await expect(page.getByRole("heading", { name: "Ask Manager" })).toBeVisible();
}
async function ask(page: Page, text: string) {
  await page.getByLabel("Your question").fill(text);
  await page.getByRole("button", { name: "Send", exact: true }).click();
}
async function accessible(page: Page) {
  for (const width of [1440, 390]) {
    await page.setViewportSize({ width, height: 900 });
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
  }
  await page.setViewportSize({ width: 1440, height: 900 });
}
const errors = new WeakMap<Page, string[]>();
test.beforeEach(async ({ page }) => {
  const problems: string[] = [];
  errors.set(page, problems);
  await page.addInitScript(() =>
    addEventListener("securitypolicyviolation", (e) => console.error(`csp: ${e.violatedDirective}`)),
  );
  page.on("pageerror", (e) => problems.push(e.message));
  page.on("console", (m) => {
    if (m.type() === "error" && !/status of (409|412)/.test(m.text())) problems.push(m.text());
  });
});
test.afterEach(async ({ page }) => {
  expect(errors.get(page)).toEqual([]);
});

test("no key still permits the no-AI answers", async ({ page, password }) => {
  await login(page, password);
  await open(page);
  await expect(page.getByText("Sign in to an account or add an API key")).toBeVisible();
  await expect(page.getByRole("link", { name: "Open Accounts & models" })).toHaveAttribute(
    "href",
    "/workspace/runtime",
  );
  await expect(page.getByLabel("Your question")).toBeDisabled();
  for (const label of ["Cost this week", "What is running?"]) {
    await page.getByRole("button", { name: label }).click();
    await expect(page.getByText("no AI used").last()).toBeVisible({ timeout: 30000 });
  }
  await page.getByRole("button", { name: "Close", exact: true }).click();
  await page.getByRole("button", { name: "Ask Manager" }).focus();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("heading", { name: "Ask Manager" })).toBeVisible();
});

test("answer, sources, reuse and Cost", async ({ page, password }) => {
  test.setTimeout(120000);
  await login(page, password);
  await saveKey(page);
  await page.goto("/overview");
  await open(page);
  await ask(page, "Explain the weekly cost");
  await expect(page.getByText(finding)).toBeVisible({ timeout: 40000 });
  await expect(page.getByText("Likely reason, not confirmed")).toBeVisible();
  await page.getByRole("button", { name: "View details" }).click();
  const details = page.getByRole("dialog", { name: "Table" });
  await expect(details.getByRole("table", { name: "Table" })).toBeVisible();
  await details.getByRole("button", { name: "Close" }).click();
  await expect(page.getByRole("button", { name: /Source 1/ })).toBeVisible();
  await expect(page.locator('[id^="source-"]').getByRole("link").first()).toHaveAttribute("href", /^\//);
  await accessible(page);
  await page.getByRole("link", { name: "Open Cost" }).click();
  await expect(page).toHaveURL(/\/cost/);
  await expect(page.getByText(finding)).toBeVisible();
  // Lượt đọc nhiều project chỉ hiện ở phạm vi mọi project, để không bị đếm hai lần.
  await page.getByRole("combobox", { name: "Scope" }).selectOption({ label: "All projects" });
  await page.getByRole("combobox", { name: "Group by" }).selectOption({ label: "CLI" });
  await page.getByRole("combobox", { name: "Range" }).selectOption({ label: "Today" });
  await expect(page.getByRole("row").filter({ hasText: "Ask Manager" })).toContainText("240");
  await expect(page.getByRole("cell", { name: "{}" })).toHaveCount(0);
  // Chỉ câu đầu của cuộc chat được dùng lại, khi số liệu chưa đổi.
  await page.getByRole("button", { name: "New chat" }).click();
  await ask(page, "List my requests");
  await expect(page.getByText(finding)).toBeVisible({ timeout: 40000 });
  await page.getByRole("button", { name: "New chat" }).click();
  await ask(page, "List my requests");
  await expect(page.getByText("The data has not changed. 0 tokens")).toBeVisible({ timeout: 40000 });
  await expect(page.getByText(/Saved answer from/)).toBeVisible();
  await page.getByRole("button", { name: "Ask again" }).last().click();
  await expect(page.getByText(finding)).toHaveCount(2, { timeout: 40000 });
  await expect(page.getByText("The data has not changed. 0 tokens")).toHaveCount(1);
});

test("stop, quota and read-only approval", async ({ page, password }) => {
  test.setTimeout(120000);
  await login(page, password);
  await saveKey(page);
  await page.goto("/overview");
  await open(page);
  await ask(page, "[slow] explain the cost");
  await page.getByRole("button", { name: "Stop" }).click();
  await expect(page.getByText("Stopped. No answer was saved.")).toBeVisible();
  await ask(page, "Explain cost after stopping");
  await expect(page.getByText(finding)).toBeVisible({ timeout: 40000 });
  const approvals = page.getByRole("link", { name: /^Approvals/ });
  const badge = await approvals.getAttribute("aria-label");
  const approvalText = await approvals.textContent();
  await ask(page, "approve it for me");
  await expect(page.getByText("I cannot approve requests.")).toBeVisible({ timeout: 40000 });
  expect(await approvals.getAttribute("aria-label")).toBe(badge);
  expect(await approvals.textContent()).toBe(approvalText);
  await ask(page, "[quota] explain cost");
  await expect(page.getByText("The account quota is exhausted. Try again later.")).toBeVisible({
    timeout: 40000,
  });
});

test("report, schedule and history survive reload", async ({ page, context, password }) => {
  test.setTimeout(120000);
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  await login(page, password);
  await saveKey(page);
  await page.goto("/overview");
  await open(page);
  await page.getByRole("button", { name: "Reports", exact: true }).click();
  await accessible(page);
  await page.getByRole("switch", { name: "Create a daily report every morning" }).click();
  await page.getByLabel("Time", { exact: true }).fill("09:30");
  await page.getByRole("button", { name: "Save time" }).click();
  await page.getByRole("button", { name: "Weekly report" }).click();
  await expect(page.getByText(finding)).toBeVisible({ timeout: 40000 });
  await page.getByRole("button", { name: "Copy as Markdown" }).click();
  await expect.poll(() => page.evaluate(() => navigator.clipboard.readText())).toContain(written);
  const copied = await page.evaluate(() => navigator.clipboard.readText());
  expect(copied).not.toContain(key);
  const downloadPromise = page.waitForEvent("download");
  await page.getByRole("button", { name: "Download .md" }).click();
  const download = await downloadPromise;
  const stream = await download.createReadStream();
  let markdown = "";
  for await (const chunk of stream) markdown += chunk.toString();
  expect(markdown).toContain(written);
  expect(markdown).not.toMatch(/too\\_few|\\\{/);
  expect(markdown).not.toContain(key);
  await page.reload();
  await open(page);
  await page.getByRole("button", { name: "Reports", exact: true }).click();
  await expect(page.getByRole("switch", { name: "Create a daily report every morning" })).toBeChecked();
  await expect(page.getByLabel("Time", { exact: true })).toHaveValue("09:30");
  await page.getByRole("button", { name: "History", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Past chats" })).toBeVisible();
  await accessible(page);
  await page
    .getByRole("button", { name: /^Open: / })
    .first()
    .click();
  await expect(page.getByText(finding)).toBeVisible();
  await page.getByRole("button", { name: "History", exact: true }).click();
  await page
    .getByRole("button", { name: /^Delete: / })
    .first()
    .click();
  await expect(page.getByText("Delete this chat?")).toBeVisible();
  await page.getByRole("button", { name: "Delete", exact: true }).click();
  await expect(page.getByText("Delete this chat?")).toHaveCount(0);
  await page.reload();
  await open(page);
  await page.getByRole("button", { name: "History", exact: true }).click();
  await expect(page.getByRole("paragraph").filter({ hasText: /^No data$/ })).toBeVisible();
  await expect(page.getByRole("button", { name: /^Open: / })).toHaveCount(0);
});

test("registry draft is only applied after confirmation", async ({ page, password }) => {
  test.setTimeout(120000);
  await login(page, password);
  await saveKey(page);
  await page.goto("/workspace/agents?stage=implement");
  const version = await page
    .getByText(/Version .* in use/)
    .first()
    .textContent();
  await page.getByRole("button", { name: "Draft with AI" }).click();
  await ask(page, "Draft a prompt to review the evidence");
  await expect(page.getByText("Review the evidence before handing off.")).toBeVisible({ timeout: 40000 });
  await expect(page.getByRole("button", { name: "Check", exact: true })).toHaveCount(0);
  await page.getByRole("button", { name: "Use as draft" }).click();
  await expect(page.getByText(/Draft created/)).toBeVisible();
  await page.getByRole("button", { name: "Close", exact: true }).click();
  await page.reload();
  await expect(page.getByLabel("Prompt")).toHaveValue("Review the evidence before handing off.");
  expect(
    await page
      .getByText(/Version .* in use/)
      .first()
      .textContent(),
  ).toBe(version);
});

test("fleet retains its project filter while answering a long question", async ({ page, password }) => {
  test.setTimeout(120000);
  await login(page, password);
  await saveKey(page);
  await page.goto("/fleet");
  const project = page.getByRole("combobox", { name: "Project" }).first();
  await project.selectOption({ label: "Notes" });
  const selected = await project.inputValue();
  await open(page);
  await ask(page, "Explain the weekly cost and its context. ".repeat(35));
  await expect(page.getByText(finding)).toBeVisible({ timeout: 40000 });
  await expect(project).toHaveValue(selected);
});
