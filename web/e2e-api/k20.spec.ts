import AxeBuilder from "@axe-core/playwright";
import type { Page } from "@playwright/test";
import { accountsOn, expect, releaseReady, test } from "./support";

async function accessible(page: Page) {
  for (const width of [1440, 390]) {
    await page.setViewportSize({ width, height: 900 });
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
  }
  await page.setViewportSize({ width: 1440, height: 900 });
}

async function createRun(page: Page, title: string) {
  await page.goto("/requests");
  await page.getByRole("combobox", { name: "Project" }).selectOption({ label: "Notes" });
  await page.getByRole("button", { name: "New request" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("Title", { exact: true }).fill(title);
  await dialog.getByRole("radio", { name: /Small change/ }).check();
  await dialog.getByRole("button", { name: "Create request" }).click();
  await page.getByRole("link", { name: "View pending approval" }).click({ timeout: 40000 });
  await page.getByRole("button", { name: /Approve plan v/ }).click();
  await expect(page.getByText("Decision recorded", { exact: true })).toBeVisible();
  await page.goto("/runs");
  await page.getByRole("link", { name: title }).click();
  const timeline = page.getByRole("list", { name: "Timeline" });
  await expect(timeline.getByRole("listitem").filter({ hasText: "Gate PR" }).getByRole("link")).toBeVisible({
    timeout: 40000,
  });
}

test("reviews agent settings and observes the fleet and system", async ({ page, context, password }) => {
  test.setTimeout(180000);
  const problems: string[] = [];
  const watch = async (tab: Page) => {
    await tab.addInitScript(() =>
      addEventListener("securitypolicyviolation", (event) =>
        console.error(`csp: ${event.violatedDirective}`),
      ),
    );
    tab.on("pageerror", (error) => problems.push(error.message));
    tab.on("console", (message) => {
      if (message.type() === "error" && !/status of (409|412)/.test(message.text()))
        problems.push(message.text());
    });
  };
  await watch(page);
  await page.goto("/login");
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page).toHaveURL(/\/overview/);
  await createRun(page, "Registry version before approval");
  await releaseReady();
  await page.goto("/workspace/agents?stage=implement");
  const prompt = page.getByLabel("Prompt");
  const original = await prompt.inputValue();
  const edited = `${original}\nReview the handoff.`;
  await prompt.fill(edited);
  await page.getByRole("button", { name: "Save draft" }).click();
  await expect(page.getByRole("button", { name: "Check", exact: true })).toBeVisible();
  const second = await context.newPage();
  await watch(second);
  await second.goto(page.url());
  const otherPrompt = second.getByLabel("Prompt");
  await expect(otherPrompt).toHaveValue(edited);
  await otherPrompt.fill(`${original}\nSecond tab text.`);
  await prompt.fill(`${edited}\nCheck the evidence.`);
  await page.getByRole("button", { name: "Save draft" }).click();
  await expect(page.getByText("Draft saved. Check it next.")).toBeVisible();
  await second.getByRole("button", { name: "Save draft" }).click();
  await expect(second.getByText("The draft changed elsewhere. Choose which text to use.")).toBeVisible();
  await expect(otherPrompt).toHaveValue(`${original}\nSecond tab text.`);
  await second.close();
  await page.getByRole("button", { name: "Check", exact: true }).click();
  await expect(page.getByRole("listitem").filter({ hasText: "Passed" }).first()).toBeVisible();
  await page.getByLabel("Reason").fill("Clearer handoff");
  await expect(page.getByRole("button", { name: "Approve version 2" })).toBeDisabled();
  await page.getByLabel("I approve this draft without an evaluation.").check();
  await page.getByRole("button", { name: "Approve version 2" }).click();
  await expect(page.getByText("Version 2 is in use for new requests.")).toBeVisible();
  await page.reload();
  await expect(prompt).toHaveValue(`${edited}\nCheck the evidence.`);
  // Request tạo sau khi duyệt chạy trọn bằng bản mới.
  await createRun(page, "Registry version after approval");

  await page.goto("/workspace/agents?stage=implement&tab=history");
  await expect(page.getByRole("cell", { name: "Clearer handoff" })).toBeVisible();
  // Bản cài chưa từng được duyệt nên không có dòng lịch sử: về nó bằng nút riêng.
  await page.getByRole("button", { name: "Use the installed version" }).click();
  const dialog = page.getByRole("dialog");
  const useInstalled = dialog.getByRole("button", { name: "Use the installed version" });
  await dialog.getByLabel("Reason").fill("Compare with the installed version");
  await useInstalled.click();
  await dialog.getByRole("checkbox").first().check();
  await useInstalled.click();
  await dialog.getByRole("checkbox").nth(1).check();
  await useInstalled.click();
  await expect(dialog).toBeHidden();
  await expect(page.getByText("Version 3 is in use for new requests.")).toBeVisible();
  await page.goto("/workspace/agents?stage=implement");
  await expect(prompt).toHaveValue(original);

  await page.goto("/workspace/agents?stage=implement&tab=history");
  await page.getByRole("button", { name: "Roll back" }).click();
  await dialog.getByLabel("Reason").fill("Restore the approved version");
  await dialog.getByRole("button", { name: "Roll back" }).click();
  await expect(dialog).toBeHidden();
  await expect(page.getByText("Version 4 is in use for new requests.")).toBeVisible();
  await page.goto("/workspace/agents?stage=implement");
  await expect(prompt).toHaveValue(`${edited}\nCheck the evidence.`);
  const order = await page.getByRole("combobox", { name: "CLI order" }).locator("option:checked").innerText();
  await accessible(page);
  await page.goto("/fleet");
  await page.locator("#main-content").getByLabel("Project", { exact: true }).selectOption({ label: "Notes" });
  await expect(page).toHaveURL(/project=fixture-workspace/);
  const fleetResponse = await page.request.get("/api/v1/fleet?projectId=fixture-workspace");
  expect(fleetResponse.ok()).toBeTruthy();
  const fleet = (await fleetResponse.json()) as {
    rows: { role: string; sources: string[]; current: { rate: number | null } }[];
  };
  const developerData = fleet.rows.find((row) => row.role === "developer");
  expect(developerData?.sources).toContain("simulated");
  expect(developerData?.current.rate).toBeNull();
  const developer = page
    .getByRole("row")
    .filter({ has: page.getByRole("cell", { name: "Developer", exact: true }) });
  await expect(developer.getByRole("cell", { name: "No data", exact: true }).first()).toBeVisible();
  await expect(page.getByText("Only simulated runs so far. They are not counted here.")).toBeVisible();
  await accessible(page);
  await page.goto("/manager");
  const status = page.getByRole("table", { name: "System status" });
  for (const group of [
    "Workflow",
    "Approvals",
    "Rules and skills",
    "Evaluations",
    "Knowledge",
    "Quality checks",
    "Accounts & models",
    "Cost",
    "Sandbox",
    "GitHub",
    "Templates",
  ]) {
    await expect(status.getByRole("cell", { name: group, exact: true })).toBeVisible();
  }
  await accessible(page);
  await status
    .getByRole("row")
    .filter({ has: page.getByRole("cell", { name: "Evaluations", exact: true }) })
    .getByRole("link")
    .click();
  await expect(page).toHaveURL(/\/evaluations/);
  await expect(page.getByRole("heading", { name: "Evaluation", level: 1 })).toBeVisible();
  await expect(page.getByRole("button", { name: /^(Activate|Roll back)/ })).toHaveCount(0);
  // Bảng chọn CLI cần chạy thật và có tài khoản; ở đây đối chiếu dữ liệu mà trang nhận.
  await accountsOn();
  await page.goto("/workspace/runtime");
  const runtime = (await (await page.request.get("/api/v1/runtime")).json()) as {
    roles: { role: string; order: string[] }[];
  };
  const names: Record<string, string> = { claude: "Claude", codex: "Codex" };
  const route = runtime.roles.find((item) => item.role === "developer");
  expect(route?.order.map((cli) => names[cli]).join(" → ")).toBe(order);
  await expect(page.getByRole("button", { name: /^(Activate|Roll back)/ })).toHaveCount(0);
  expect(problems).toEqual([]);
});
