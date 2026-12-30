import AxeBuilder from "@axe-core/playwright";
import type { Page } from "@playwright/test";
import { accountsOn, continueWorker, expect, quotaWait, stopWorker, test } from "./support";

const key = (kind: string) => ["test", "key", kind, "k19"].join("-");
const accountCard = (page: Page, name: string) =>
  page.getByRole("listitem").filter({ has: page.getByRole("heading", { name, exact: true, level: 2 }) });
async function login(page: Page, password: string) {
  await page.goto("/login");
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page).toHaveURL(/\/overview/);
}
async function openKey(page: Page, name: string) {
  await page.getByRole("button", { name: "Add account" }).click();
  await page.getByRole("button", { name: /^API key/ }).click();
  const dialog = page.getByRole("dialog", { name: "Add API key" });
  await dialog.getByLabel("Name", { exact: true }).fill(name);
  await dialog.getByLabel("Models to turn on").fill("light-model\nstrong-model");
  return dialog;
}
async function saveKey(page: Page, name: string) {
  const dialog = await openKey(page, name);
  await dialog.getByLabel("API key", { exact: true }).fill(key("good"));
  await dialog.getByRole("button", { name: "Check", exact: true }).click();
  await expect(dialog.getByRole("button", { name: "Save account" })).toBeEnabled({ timeout: 30000 });
  await dialog.getByRole("button", { name: "Save account" }).click();
  await expect(dialog).toBeHidden({ timeout: 30000 });
  await expect(accountCard(page, name).getByRole("heading", { name, exact: true, level: 2 })).toBeVisible();
}

test("checks, orders, refreshes and removes API key accounts", async ({ page, password }) => {
  test.setTimeout(120000); // Kiểm model và lưu chờ worker.
  await login(page, password);
  await page.goto("/workspace/runtime");
  const dialog = await openKey(page, "First account");
  await dialog.getByLabel("API key", { exact: true }).fill(key("bad"));
  await dialog.getByRole("button", { name: "Check", exact: true }).click();
  await expect(
    dialog.getByText("The provider rejected the key. Paste it again or create a new one."),
  ).toBeVisible({ timeout: 30000 });
  await expect(dialog.getByRole("button", { name: "Save account" })).toBeDisabled();
  await dialog.getByLabel("API key", { exact: true }).fill(key("good"));
  await dialog.getByRole("button", { name: "Check", exact: true }).click();
  await expect(dialog.getByRole("button", { name: "Save account" })).toBeEnabled({ timeout: 30000 });
  await dialog.getByRole("button", { name: "Save account" }).click();
  await expect(dialog).toBeHidden({ timeout: 30000 });
  expect((await page.content()).includes(key("good"))).toBe(false);
  const first = accountCard(page, "First account");
  await expect(first).toContainText("Active");
  const manage = (label: string) =>
    page.getByRole("button", { name: `Edit, turn off or remove ${label}` }).click();
  const parallel = page.getByRole("combobox", { name: "Concurrent stages First account" });
  await manage("First account");
  await expect(parallel).toHaveValue("2");
  await parallel.selectOption("3");
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await expect
    .poll(async () => {
      const view = await (await page.request.get("/api/v1/accounts")).json();
      return view.clis
        .flatMap((group: { accounts: { label: string; maxParallel: number }[] }) => group.accounts)
        .find((account: { label: string }) => account.label === "First account")?.maxParallel;
    })
    .toBe(3);
  await page.reload();
  await expect(first).toContainText("/ 3 stages at once");
  await first.getByRole("button", { name: /^Models .*First account$/ }).click();
  for (const model of ["light-model", "strong-model"]) {
    await expect(first.getByRole("listitem").filter({ hasText: model })).toContainText("Available");
    await expect(first.getByRole("switch", { name: `Allow ${model} · First account` })).toBeChecked();
  }
  await first.getByRole("button", { name: "Get list First account" }).click();
  await expect(page.getByText("Model list updated. New models stay off.")).toBeVisible({ timeout: 30000 });
  const light = first.getByRole("switch", { name: "Allow light-model · First account" });
  await light.click();
  await expect(light).not.toBeChecked();
  await light.click();
  await expect(light).toBeChecked();
  await saveKey(page, "Second account");
  const second = accountCard(page, "Second account");
  await manage("Second account");
  await page.getByRole("button", { name: "Use first Second account" }).click();
  await expect(second).toContainText("Order 1");
  await page.reload();
  await expect(second).toContainText("Order 1");
  await manage("Second account");
  await page.getByRole("button", { name: "Turn off Second account" }).click();
  await expect(second.getByText("Off", { exact: true })).toBeVisible();
  await manage("Second account");
  await page.getByRole("button", { name: "Turn on Second account" }).click();
  await expect(second.getByText("Active", { exact: true })).toBeVisible();
  await manage("Second account");
  await page.getByRole("button", { name: "Remove Second account" }).click();
  await page
    .getByRole("dialog", { name: "Remove Second account?" })
    .getByRole("button", { name: "Remove account Second account" })
    .click();
  await expect(accountCard(page, "Second account")).toHaveCount(0);
});

test("signs in both CLIs and shows an account for each role", async ({ page, password }) => {
  test.setTimeout(120000); // Hai phiên CLI giả và kiểm model bất đồng bộ.
  await accountsOn();
  await login(page, password);
  await page.goto("/workspace/runtime");
  await page.getByRole("button", { name: "Add account" }).click();
  await page.getByRole("button", { name: /Sign in with a Claude plan/ }).click();
  let dialog = page.getByRole("dialog");
  await dialog.getByLabel("Name", { exact: true }).fill("Claude account");
  await dialog.getByRole("radio", { name: /Paste code/ }).check();
  await dialog.getByRole("button", { name: "Start sign-in" }).click();
  const code = dialog.getByLabel("Code from the Claude page");
  await code.fill(["wrong", "code"].join("-"), { timeout: 30000 });
  await dialog.getByRole("button", { name: "Submit code" }).click();
  await expect(dialog.getByText("Claude did not accept this code. Copy it again from the page.")).toBeVisible(
    { timeout: 30000 },
  );
  await code.fill(["test", "code", "ok"].join("-"));
  await dialog.getByRole("button", { name: "Submit code" }).click();
  await expect(dialog.getByRole("heading", { name: "Signed in" })).toBeVisible({ timeout: 30000 });
  await dialog.getByRole("button", { name: "Done" }).click();
  await expect(accountCard(page, "Claude account")).toContainText(/Not checked|Active/);
  await page.getByRole("button", { name: "Add account" }).click();
  await page.getByRole("button", { name: /Sign in with a ChatGPT plan/ }).click();
  dialog = page.getByRole("dialog");
  await dialog.getByLabel("Name", { exact: true }).fill("Codex account");
  await dialog.getByRole("radio", { name: /Device code/ }).check();
  await dialog.getByRole("button", { name: "Start sign-in" }).click();
  await expect(dialog.getByRole("heading", { name: "Signed in" })).toBeVisible({ timeout: 30000 });
  await dialog.getByRole("button", { name: "Done" }).click();
  await expect(accountCard(page, "Codex account")).toContainText(/Not checked|Active/);
  await saveKey(page, "Model test account");
  await page.getByRole("button", { name: /^Models .*Model test account$/ }).click();
  for (const model of ["extra-model-one", "extra-model-two"]) {
    const add = page.getByRole("button", { name: "Add a model by name Model test account" });
    const toggle = page.getByRole("switch", { name: `Allow ${model} · Model test account` });
    await expect(toggle).toHaveCount(0);
    await expect(add).toBeEnabled({ timeout: 30000 });
    await add.click();
    const modelDialog = page.getByRole("dialog", { name: "Add a model by name: Model test account" });
    await modelDialog.getByLabel("Model name").fill(model);
    await modelDialog.getByRole("button", { name: "Test and add" }).click();
    await expect(page.getByText(`${model} works and is on.`)).toBeVisible({ timeout: 30000 });
    await expect(toggle).toBeChecked();
  }
  await page.goto("/workspace/assignments");
  for (const name of [
    "Analyst",
    "Planner",
    "Developer, normal work",
    "Developer, hard work",
    "UI designer",
    "Tester",
    "Reviewer",
  ]) {
    const row = page.getByRole("region", { name, exact: true });
    await expect(row.getByRole("button", { name: `Change: ${name}` })).toBeVisible();
    await expect(row).toContainText(/Claude account|Codex account|Model test account/);
  }
});

test("offers browser sign-in for both CLIs and cancels it", async ({ page, password }) => {
  test.setTimeout(120000);
  await accountsOn();
  await login(page, password);
  await page.goto("/workspace/runtime");
  for (const name of ["Claude", "ChatGPT"]) {
    await page.getByRole("button", { name: "Add account" }).click();
    await page.getByRole("button", { name: new RegExp(`Sign in with a ${name} plan`) }).click();
    const dialog = page.getByRole("dialog");
    await expect(dialog.getByRole("radio", { name: /Browser on this machine/ })).toBeChecked();
    await dialog.getByLabel("Name", { exact: true }).fill(`${name} browser`);
    await dialog.getByRole("button", { name: "Start sign-in" }).click();
    await expect(dialog.getByRole("link", { name: "Open" })).toBeVisible({ timeout: 30000 });
    await expect(dialog.getByLabel("Code from the Claude page")).toHaveCount(0);
    await dialog.getByRole("button", { name: "Cancel sign-in" }).click();
    await dialog.getByRole("button", { name: "Close" }).click();
  }
});

test("approves a plan and wakes quota wait; runs retain routing evidence", async ({ page, password }) => {
  test.setTimeout(120000); // Plan và đánh thức cần worker chạy nhiều bước.
  await accountsOn();
  await login(page, password);
  await page.goto("/requests");
  await page.getByRole("combobox", { name: "Project" }).selectOption({ label: "Notes" });
  await page.getByRole("button", { name: "New request" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("Title", { exact: true }).fill("Quota recovery check");
  await dialog.getByRole("radio", { name: /Small change/ }).check();
  await dialog.getByRole("button", { name: "Create request" }).click();
  await expect(page.getByRole("link", { name: "View pending approval" })).toBeVisible({ timeout: 40000 });
  const response = await page.request.get("/api/v1/projects/fixture-workspace/snapshot");
  expect(response.ok()).toBeTruthy();
  const snapshot = (await response.json()) as {
    requests: { title: string; data: { request_id: string; key: string } }[];
  };
  const request = snapshot.requests.find((item) => item.title === "Quota recovery check");
  expect(request).toBeDefined();
  await page.getByRole("link", { name: "View pending approval" }).click();
  await expect(page.getByText(/Allowed for this plan:/)).toContainText(/Claude|Codex/);
  await stopWorker();
  try {
    await page.getByRole("button", { name: /Approve plan v/ }).click();
    await expect(page.getByText("Decision recorded", { exact: true })).toBeVisible();
    await quotaWait(request!.data.request_id);
    await page.goto(`/requests/${encodeURIComponent(request!.data.key)}`);
    await expect(page.getByText(/Waiting for quota\. Next try at/)).not.toContainText("No data");
    await page.getByRole("button", { name: "Try now" }).click();
  } finally {
    await continueWorker();
  }
  await expect(page.getByText(/Waiting for quota\. Next try at/)).toHaveCount(0, { timeout: 40000 });
  await page.goto("/runs/REQ-079");
  await expect(page.getByText(/Account: Work account/)).toBeVisible();
  await expect(page.getByText(/Skipped Backup account: Out of quota/)).toBeVisible();
});

test("model and route tables are keyboard accessible at mobile width", async ({ page, password }) => {
  test.setTimeout(90000); // Thêm tài khoản chờ kiểm model và ghi credential.
  await page.setViewportSize({ width: 390, height: 844 });
  await accountsOn();
  await login(page, password);
  await page.goto("/workspace/runtime");
  await saveKey(page, "Mobile account");
  await page.getByRole("button", { name: /^Models .*Mobile account$/ }).click();
  await page.goto("/workspace/assignments");
  const regions = [page.getByRole("button", { name: /Change: Planner/ })];
  await page.locator("body").click({ position: { x: 1, y: 1 } });
  for (const region of regions) {
    let reached = false;
    for (let i = 0; i < 100; i++) {
      await page.keyboard.press("Tab");
      if (await region.evaluate((element) => element === document.activeElement)) {
        reached = true;
        break;
      }
    }
    expect(reached).toBe(true);
  }
  const result = await new AxeBuilder({ page }).analyze();
  expect(result.violations).toEqual([]);
});
