import AxeBuilder from "@axe-core/playwright";
import { expect, notifyOff, test } from "./support";

type Page = import("@playwright/test").Page;
type Snapshot = {
  streamSeq: number;
  gates: { gateRunId: string; state: string; revision: number; decisionId?: string | null }[];
  events: { type: string; stream_seq: number }[];
};

// Đọc thẳng API bằng phiên của tab, để so với điều màn hình đang nói.
function read<T>(page: Page, path: string): Promise<T> {
  return page.evaluate(
    async (url) => (await fetch(url)).json(),
    `/api/v1/projects/fixture-workspace/${path}`,
  );
}

async function login(page: Page, password: string) {
  await page.goto("/login");
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).toHaveURL(/\/overview/);
}

test("two tabs review one plan: A approves, B is stale, then offline, then both agree", async ({
  page: a,
  context,
  browser,
  password,
}) => {
  await login(a, password);
  // B dùng chung phiên nhưng có mạng riêng, vì Playwright ngắt mạng theo context.
  const contextB = await browser.newContext({
    ignoreHTTPSErrors: true,
    storageState: await context.storageState(),
  });
  try {
    const b = await contextB.newPage();
    await Promise.all([a.goto("/approvals/AP-PLAN-1"), b.goto("/approvals/AP-PLAN-1")]);
    const approve = (page: Page) => page.getByRole("button", { name: "Approve plan v2" });
    await expect(approve(a)).toBeEnabled();
    await expect(approve(b)).toBeEnabled();
    const before = await read<Snapshot>(a, "snapshot");

    // Quyết định của B rời máy trước nhưng tới server sau quyết định của A.
    let release = () => {};
    const held = new Promise<void>((resolve) => (release = resolve));
    await b.route("**/approvals", async (route) => {
      if (route.request().method() === "POST") await held;
      await route.continue();
    });
    const answered = b.waitForResponse(
      (response) => response.url().endsWith("/approvals") && response.request().method() === "POST",
    );
    await approve(b).click();
    await approve(a).click();
    await expect(a.getByText("Decision recorded", { exact: true })).toBeVisible();
    release();
    expect((await answered).status()).toBe(412);
    await expect(
      b.getByText("The version changed. Review the latest evidence before deciding.").first(),
    ).toBeVisible();
    await expect(b.getByRole("heading", { name: "What changed" })).toBeVisible();

    await contextB.setOffline(true);
    await expect(b.getByText(/^Offline\. Showing data from/)).toBeVisible();
    await contextB.setOffline(false);
    await expect(b.getByText(/^Offline\. Showing data from/)).toHaveCount(0);

    const [seenByA, seenByB] = [await read<Snapshot>(a, "snapshot"), await read<Snapshot>(b, "snapshot")];
    const gate = (snapshot: Snapshot) => snapshot.gates.find((item) => item.gateRunId === "AP-PLAN-1")!;
    expect(gate(seenByA)).toEqual(gate(seenByB));
    expect(gate(seenByA)).toMatchObject({ state: "decided" });
    const decisions = seenByA.events.filter(
      (event) => event.type === "decide" && event.stream_seq > before.streamSeq,
    );
    expect(decisions).toHaveLength(1);
    await Promise.all([a.reload(), b.reload()]);
    for (const page of [a, b]) {
      await expect(page.getByText(/Approved/).first()).toBeVisible();
      await expect(approve(page)).toHaveCount(0);
    }
  } finally {
    await contextB.close();
  }
});

test("creating a request survives reload and reaches the plan gate", async ({ page, password }) => {
  await login(page, password);
  await page.goto("/requests");
  await page.getByRole("combobox", { name: "Project" }).selectOption({ label: "Notes" });
  await page.getByRole("button", { name: "New request" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("Title", { exact: true }).fill("HTTPS persistence check");
  await dialog.getByRole("radio", { name: /Small change/ }).check();
  await dialog.getByRole("button", { name: "Create request" }).click();
  await expect(page.getByRole("heading", { name: /HTTPS persistence check/, level: 1 })).toBeVisible();
  await page.reload();
  await expect(page.getByRole("heading", { name: /HTTPS persistence check/, level: 1 })).toBeVisible();
  await expect(page.getByRole("link", { name: "View pending approval" })).toBeVisible({ timeout: 15000 });
  await page.getByRole("link", { name: "View pending approval" }).click();
  await expect(page.getByRole("button", { name: /Approve plan v/ })).toBeVisible();
});

test("reload shows database state even when localStorage holds a fixture", async ({ page, password }) => {
  await login(page, password);
  await page.evaluate(() => localStorage.setItem("aegisflow-studio-fixture", "{broken"));
  await page.goto("/requests/REQ-071");
  await page.reload();
  await expect(page.getByRole("heading", { name: /REQ-071/ })).toBeVisible();
  await expect(page.getByText(/sample.*reset/i)).toHaveCount(0);
});

test("eight tabs all receive an event and can still send a command", async ({ page, context, password }) => {
  await login(page, password);
  const tabs = [page, ...(await Promise.all(Array.from({ length: 7 }, () => context.newPage())))];
  await Promise.all(tabs.map((tab) => tab.goto("/approvals/AP-PLAN-1")));
  await Promise.all(
    tabs.map((tab) => expect(tab.getByRole("button", { name: "Approve plan v2" })).toBeEnabled()),
  );
  await tabs[0].getByRole("button", { name: "Approve plan v2" }).click();
  await expect(tabs[0].getByText("Decision recorded", { exact: true })).toBeVisible({ timeout: 10000 });
  await Promise.all(
    tabs
      .slice(1)
      .map((tab) =>
        expect(tab.getByText("The version changed. Review the latest evidence before deciding.")).toBeVisible(
          { timeout: 10000 },
        ),
      ),
  );
  const sender = tabs[7];
  await sender.goto("/requests");
  await sender.getByRole("combobox", { name: "Project" }).selectOption({ label: "Notes" });
  await sender.getByRole("button", { name: "New request" }).click();
  const dialog = sender.getByRole("dialog");
  await dialog.getByLabel("Title", { exact: true }).fill("Command with eight tabs");
  await dialog.getByRole("radio", { name: /Small change/ }).check();
  await dialog.getByRole("button", { name: "Create request" }).click();
  await expect(sender.getByRole("heading", { name: /Command with eight tabs/, level: 1 })).toBeVisible({
    timeout: 10000,
  });
});

test("an event still arrives within one poll when NOTIFY is off", async ({ page, context, password }) => {
  await login(page, password);
  const other = await context.newPage();
  await Promise.all([page.goto("/approvals/AP-PLAN-1"), other.goto("/approvals/AP-PLAN-1")]);
  await expect(page.getByRole("button", { name: "Approve plan v2" })).toBeEnabled();
  await expect(other.getByRole("button", { name: "Approve plan v2" })).toBeEnabled();
  await notifyOff();
  await page.getByRole("button", { name: "Approve plan v2" }).click();
  await expect(
    other.getByText("The version changed. Review the latest evidence before deciding."),
  ).toBeVisible({ timeout: 8000 });
});

test("logout in one tab ends the other tab's session", async ({ page, context, password }) => {
  await login(page, password);
  const other = await context.newPage();
  await other.goto("/overview");
  await expect(other.getByRole("heading", { name: "Overview" })).toBeVisible();
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page).toHaveURL(/\/login/);
  await expect(other).toHaveURL(/\/login/, { timeout: 25000 });
});

test("a blocked approval shows its reasons and records nothing", async ({ page, password }) => {
  const gateRunId = "fixture-workspace-14-gate-4";
  await login(page, password);
  await page.goto(`/approvals/${gateRunId}`);
  await expect(page.getByText("Resolve blocking security findings.").first()).toBeVisible();
  await expect(page.getByRole("button", { name: /^Approve PR/ })).toBeDisabled();

  // Giao diện đã khóa nút; gửi thẳng để chắc server cũng từ chối.
  const before = await read<Snapshot>(page, "snapshot");
  const answer = await page.evaluate(async (id) => {
    const base = "/api/v1/projects/fixture-workspace";
    const { csrfToken } = await (await fetch("/api/v1/session")).json();
    const gate = (await (await fetch(`${base}/snapshot`)).json()).gates.find(
      (item: { gateRunId: string }) => item.gateRunId === id,
    );
    const response = await fetch(`${base}/requests/${gate.requestId}/approvals`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-CSRF-Token": csrfToken,
        "Idempotency-Key": "blocked-approval",
        "If-Match": gate.etag,
      },
      body: JSON.stringify({
        gateRunId: id,
        gate: gate.gate,
        revision: gate.revision,
        digest: gate.digest,
        decision: "approve",
      }),
    });
    return { status: response.status, body: await response.json() };
  }, gateRunId);
  expect(answer.body.reasons).toContain("blocking_findings");
  expect(answer.status).toBeGreaterThanOrEqual(400);
  expect(await read<Snapshot>(page, "snapshot")).toEqual(before);
});

test("the console has no serious accessibility violation on login and review", async ({ page, password }) => {
  await page.goto("/login");
  const loginResult = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
    .analyze();
  expect(
    loginResult.violations.filter((item) => item.impact === "serious" || item.impact === "critical"),
  ).toEqual([]);
  await login(page, password);
  await page.goto("/approvals/AP-PLAN-1");
  await expect(page.getByRole("button", { name: "Approve plan v2" })).toBeVisible();
  const reviewResult = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
    .analyze();
  expect(
    reviewResult.violations.filter((item) => item.impact === "serious" || item.impact === "critical"),
  ).toEqual([]);
});

test("the shell controls never cover a page action", async ({ page, password }) => {
  await login(page, password);
  for (const width of [1440, 1024]) {
    await page.setViewportSize({ width, height: 900 });
    for (const path of ["/overview", "/requests", "/workspace/repositories"]) {
      await page.goto(path);
      const action = page
        .locator("main header")
        .getByRole("link")
        .or(page.locator("main header").getByRole("button"));
      await expect(action.first()).toBeVisible();
      const badge = (await page
        .locator("main")
        .getByText("Simulated", { exact: true })
        .first()
        .boundingBox())!;
      for (const item of await action.all()) {
        const box = (await item.boundingBox())!;
        const apart =
          box.x + box.width <= badge.x || box.y >= badge.y + badge.height || box.y + box.height <= badge.y;
        expect(apart, `${path} at ${width}`).toBe(true);
      }
    }
  }
});
