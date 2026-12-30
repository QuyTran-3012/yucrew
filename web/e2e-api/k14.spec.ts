import { request, type Locator, type Page } from "@playwright/test";
import { expect, test } from "./support";

const project = "fixture-workspace";
const lesson = "Keep unsent fields when handling PATCH.";
const held = "Skip slow tests";

async function lessonsLearnt() {
  const port = process.env.E2E_API_PORT ?? "18100";
  const api = await request.newContext({ baseURL: `http://127.0.0.1:${port}` });
  try {
    const data = { kind: "lessons_learnt", projectId: project };
    expect((await api.post("/__test__/fault", { data })).ok()).toBeTruthy();
  } finally {
    await api.dispose();
  }
}

/** Gom lỗi console và yêu cầu bị chặn của một trang. `stale` cho đúng một 412 cố ý. */
async function watch(page: Page, problems: string[], stale = false) {
  await page.addInitScript(() =>
    addEventListener("securitypolicyviolation", (event) =>
      console.error(`csp: ${event.violatedDirective} ${event.blockedURI}`),
    ),
  );
  page.on("pageerror", (error) => problems.push(`page: ${error.message}`));
  page.on("console", (message) => {
    if (message.type() !== "error") return;
    if (stale && /status of 412/.test(message.text())) return;
    problems.push(`console: ${message.text()}`);
  });
  page.on("requestfailed", (failed) => {
    const why = failed.failure()?.errorText ?? "";
    // Rời trang làm trình duyệt hủy yêu cầu đang chạy; bị chặn thì có mã khác.
    if (why !== "net::ERR_ABORTED") problems.push(`request: ${why} ${failed.url()}`);
  });
}

async function signIn(page: Page, password: string) {
  await page.goto("/login");
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page).toHaveURL(/\/overview/);
}

async function confirm(page: Page, button: Locator, prepare?: (dialog: Locator) => Promise<void>) {
  await button.click();
  const dialog = page.getByRole("dialog");
  await prepare?.(dialog);
  await dialog.getByRole("button", { name: "Confirm", exact: true }).click();
  await expect(dialog).toHaveCount(0);
  await expect(page.getByText("Recorded.", { exact: true })).toBeVisible();
}

const row = (page: Page, table: string, title: string) =>
  page.getByRole("table", { name: table }).getByRole("row").filter({ hasText: title });

test("the owner reviews, publishes, shares and revokes a lesson", async ({ page, context, password }) => {
  test.setTimeout(90000);
  const problems: string[] = [];
  await watch(page, problems);
  await signIn(page, password);
  await lessonsLearnt();
  await page.reload();
  const waiting = page.locator("section").filter({ hasText: "Knowledge waiting for you" });
  await expect(waiting.getByText("1 to approve, 0 to publish.")).toBeVisible();
  await waiting.getByRole("link", { name: "Open Knowledge" }).click();
  await expect(page.getByRole("tab", { name: "Waiting for you (1)" })).toBeVisible();
  await expect(row(page, "This project", held)).toContainText("Waiting for approval");

  // Bản bị giữ nói rõ rule bằng một câu.
  await page.getByRole("link", { name: held, exact: true }).click();
  await page.getByRole("link", { name: "Version 1", exact: true }).click();
  await expect(
    page.getByText("Held: it contradicts the rule “tests.required” in AGENTS.md (line 2)."),
  ).toBeVisible();

  await page.goto("/knowledge?tab=project");
  await page.getByRole("link", { name: lesson, exact: true }).click();
  await expect(page.getByText("Served now: Nothing is served.")).toBeVisible();
  await page.getByRole("link", { name: "Version 1", exact: true }).click();
  await expect(page.getByText("Draft", { exact: true })).toBeVisible();

  // Tab thứ hai giữ trạng thái cũ.
  const second = await context.newPage();
  await watch(second, problems, true);
  await second.goto(page.url());
  await second.getByRole("button", { name: "Edit as new draft" }).click();
  await second.getByLabel("Draft text").fill("Typed in the second tab.");

  await page.getByRole("button", { name: "Edit as new draft" }).click();
  await page.getByLabel("Draft text").fill("Send only the changed fields when handling PATCH.");
  await page.getByRole("button", { name: "Save draft" }).click();
  await expect(page.getByText("Recorded.", { exact: true })).toBeVisible();
  await expect(page.getByText("Version 2", { exact: true })).toBeVisible();

  await second.getByRole("button", { name: "Save draft" }).click();
  await expect(second.getByRole("alert").filter({ hasText: "This changed while you were" })).toBeVisible();
  await expect(second.getByLabel("Draft text")).toHaveValue("Typed in the second tab.");
  // Màn hình tải lại trạng thái mới nhưng không tự gửi gì: vẫn chỉ có hai bản.
  await second.goto(second.url().replace(/&version=[^&]+/, ""));
  await expect(second.getByRole("link", { name: "Version 2", exact: true })).toBeVisible();
  await expect(second.getByRole("link", { name: "Version 3", exact: true })).toHaveCount(0);
  await second.close();

  await confirm(page, page.getByRole("button", { name: "Submit for approval", exact: true }));
  await confirm(page, page.getByRole("button", { name: "Approve", exact: true }));
  await confirm(page, page.getByRole("button", { name: "Publish", exact: true }), async (dialog) => {
    const accept = dialog.getByLabel("Not measured; publish anyway");
    await expect(accept).not.toBeChecked();
    await dialog.getByRole("button", { name: "Confirm", exact: true }).click();
    await expect(dialog.getByRole("alert")).toContainText("Confirm that you want to publish");
    await accept.check();
  });
  await expect(page.getByText("Published", { exact: true })).toBeVisible();

  await page.getByRole("link", { name: "Back to the source" }).click();
  const served = page.getByText(/^Served now: Version 2 · [0-9a-f]{12}$/);
  await expect(served).toBeVisible();
  await page.reload();
  await expect(served).toBeVisible();

  await page.getByRole("link", { name: "Version 2", exact: true }).click();
  await confirm(page, page.getByRole("button", { name: "Share", exact: true }));
  await page.goto("/knowledge?tab=shared");
  const copy = row(page, "Shared", lesson);
  await expect(copy).toContainText("Draft");
  await expect(copy).toContainText("Nothing is served.");

  await page.goto("/knowledge?tab=project");
  await page.getByRole("link", { name: lesson, exact: true }).click();
  await page.getByRole("link", { name: "Version 2", exact: true }).click();
  await confirm(page, page.getByRole("button", { name: "Revoke this version" }), async (dialog) => {
    await dialog.getByRole("radio", { name: /Rights problem/ }).check();
  });
  await page.reload();
  await expect(page.getByText("Revoked", { exact: true })).toBeVisible();
  await page.getByRole("link", { name: "Back to the source" }).click();
  await expect(page.getByText("Served now: Nothing is served.")).toBeVisible();
  await expect(page.getByText(/version 2: revoked by .*Rights problem/i)).toBeVisible();
  await page.goto("/knowledge?tab=shared");
  await page.reload();
  await expect(row(page, "Shared", lesson)).toContainText("Revoked");

  await page.goto("/knowledge?tab=proposals");
  const proposals = page.getByRole("region", { name: "Proposals", exact: true });
  await expect(proposals.getByText(`+ ${lesson}`)).toBeVisible();
  await expect(proposals.getByRole("button")).toHaveCount(1);
  await expect(proposals.getByRole("button", { name: /copy/i })).toBeVisible();

  expect(problems).toEqual([]);
});

test("a manager sees no command", async ({ page, password }) => {
  const problems: string[] = [];
  await watch(page, problems);
  await signIn(page, password);
  await lessonsLearnt();
  // API thật chỉ cho chủ đăng nhập bằng mật khẩu: đổi vai trong câu trả lời phiên để thử màn hình.
  await page.route("**/api/v1/session", async (route) => {
    const response = await route.fetch();
    const body = await response.json();
    await route.fulfill({ response, json: { ...body, actor: { ...body.actor, kind: "manager" } } });
  });
  const commands = /Edit as new draft|Submit for approval|Approve|Publish|Share|Revoke/;
  for (const [title, shown] of [
    [lesson, "Draft"],
    [held, "Waiting for approval"],
  ]) {
    const asked = page.waitForResponse("**/api/v1/session");
    await page.goto("/knowledge?tab=project");
    await asked;
    await page.getByRole("link", { name: title, exact: true }).click();
    await expect(page.getByRole("heading", { name: "Origins" })).toBeVisible();
    await expect(page.getByRole("button", { name: commands })).toHaveCount(0);
    await page.getByRole("link", { name: "Version 1", exact: true }).click();
    await expect(page.getByText(shown, { exact: true })).toBeVisible();
    await expect(page.getByRole("button", { name: commands })).toHaveCount(0);
  }
  expect(problems).toEqual([]);
});
