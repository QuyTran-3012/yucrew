import AxeBuilder from "@axe-core/playwright";
import { mkdir } from "node:fs/promises";
import { request, type Page } from "@playwright/test";
import { expect, releaseReady, test } from "./support";

const shop = "fixture-workspace";
const foreign = "fixture-sandbox";

async function signIn(page: Page, password: string) {
  await page.goto("/login");
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page).toHaveURL(/\/overview/);
}
async function seedLibrary(data: Record<string, string>) {
  const port = process.env.E2E_API_PORT ?? "18100";
  const api = await request.newContext({ baseURL: `http://127.0.0.1:${port}` });
  try {
    const response = await api.post("/__test__/fault", { data, timeout: 60000 });
    expect(response.ok(), await response.text()).toBeTruthy();
    return (await response.json()) as { runId?: string };
  } finally {
    await api.dispose();
  }
}
async function read<T>(page: Page, path: string): Promise<T> {
  const response = await page.request.get(`/api/v1${path}`);
  expect(response.ok(), path).toBeTruthy();
  return (await response.json()) as T;
}
type Release = { digest: string; version: string; state: string; active: boolean };
type Item = {
  id: string;
  state: string;
  content: unknown;
  sources: { digest: string | null; revokedReason: string | null }[] | null;
};
const release = async (page: Page, digest: string) =>
  (await read<{ items: Release[] }>(page, "/library/releases")).items.find((item) => item.digest === digest);

/** Nhập bản cài sẵn rồi duyệt, trả digest và phiên bản. */
async function importAndApprove(page: Page) {
  await page.goto("/library");
  const installed = await read<{ digest: string; imported: boolean }>(page, "/library/installed");
  expect(installed.imported).toBe(false);
  const dialog = page.getByRole("dialog");
  const releases = page.locator("details").filter({ has: page.locator("summary", { hasText: "Releases" }) });
  if ((await releases.getAttribute("open")) === null) await releases.locator("summary").click();
  await page.getByRole("button", { name: "Import library" }).click();
  await dialog.getByRole("button", { name: "Confirm import" }).click();
  await expect(dialog.getByText("Library imported.")).toBeVisible();
  await dialog.getByRole("button", { name: "Close" }).click();
  const imported = await release(page, installed.digest);
  expect(imported).toMatchObject({ state: "verified", active: false });
  await page.getByRole("button", { name: imported!.version, exact: true }).click();
  await page.getByRole("button", { name: "Approve release" }).click();
  await dialog.getByRole("button", { name: "Confirm approval" }).click();
  await expect(dialog.getByText("Release approved.")).toBeVisible();
  await dialog.getByRole("button", { name: "Close" }).click();
  await expect.poll(async () => (await release(page, installed.digest))?.state).toBe("approved");
  return { digest: installed.digest, version: imported!.version };
}
/** Chọn bản phát hành trong Agent Registry và đưa vào dùng. */
async function putIntoForce(page: Page, library: { digest: string; version: string }) {
  await page.goto("/workspace/agents?stage=plan");
  await page
    .getByRole("combobox", { name: "Release" })
    .selectOption({ label: `${library.version} · Approved` });
  await page.getByRole("button", { name: "Save draft" }).click();
  await page.getByRole("button", { name: "Check", exact: true }).click();
  await expect(page.getByText("The approved release is available.").first()).toBeVisible({ timeout: 30000 });
  await page.getByLabel("Reason").fill("Use the reviewed library");
  await expect(page.getByRole("button", { name: /^Approve version/ })).toBeDisabled();
  await page.getByLabel("I approve this draft without an evaluation.").check();
  await page.getByRole("button", { name: /^Approve version/ }).click();
  await expect(page.getByText("Version 2 is in use for new requests.")).toBeVisible();
  await expect.poll(async () => (await release(page, library.digest))?.active).toBe(true);
}
async function createRequest(page: Page, project: string, title: string) {
  await page.goto("/requests");
  await page.getByRole("combobox", { name: "Project" }).selectOption(project);
  await page.getByRole("button", { name: "New request" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("Title", { exact: true }).fill(title);
  await dialog.getByRole("radio", { name: /Small change/ }).check();
  await dialog.getByRole("button", { name: "Create request" }).click();
  const link = page.getByRole("link", { name: "View pending approval" });
  await expect(link).toBeVisible({ timeout: 40000 });
  const list = await read<{ items: { data: { request_id: string }; title: string }[] }>(
    page,
    `/projects/${project}/requests`,
  );
  const found = list.items.find((item) => item.title === title);
  expect(found).toBeDefined();
  return found!.data.request_id;
}
/** axe và tràn ngang ở ba cỡ, hai ngôn ngữ; ảnh để so với mockup. */
async function inspect(page: Page, name: string) {
  const folder = "test-results-api/k22";
  await mkdir(folder, { recursive: true });
  for (let turn = 0; turn < 2; turn++) {
    for (const width of [1440, 1024, 390]) {
      await page.setViewportSize({ width, height: 900 });
      expect((await new AxeBuilder({ page }).analyze()).violations, `${name} ${width}`).toEqual([]);
      expect(
        await page.evaluate(() => document.documentElement.scrollWidth - innerWidth),
        `${name} ${width}`,
      ).toBeLessThanOrEqual(0);
      const language = await page.evaluate(() => document.documentElement.lang);
      await page.screenshot({ path: `${folder}/${name}-${language}-${width}.png` });
    }
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.getByRole("button", { name: /Switch to Vietnamese|Chuyển sang tiếng Anh/ }).click();
  }
}

test("a library goes from import to a run, and a withdrawal reaches every place", async ({
  page,
  context,
  password,
}) => {
  test.setTimeout(240000);
  page.setDefaultTimeout(20000);
  const problems: string[] = [];
  page.on("pageerror", (error) => problems.push(error.message));
  await signIn(page, password);
  const library = await importAndApprove(page);
  await releaseReady();
  await putIntoForce(page, library);
  await inspect(page, "registry");

  // Dò được hai app khác phiên bản, chưa ai xác nhận thì chưa có gì hiệu lực.
  await seedLibrary({ kind: "library_repository", projectId: shop });
  const before = await createRequest(page, shop, "Before the stacks are confirmed");
  await page.goto(`/projects/${shop}/library`);
  await expect(page.getByText("Not confirmed yet. Nothing is applied.")).toBeVisible();
  const folders = page.getByLabel("Folder", { exact: true });
  await expect(folders.first()).toHaveValue("apps/admin");
  type Binding = {
    binding: { scopes: { path: string; stack_id: string; versions: Record<string, string> }[] } | null;
    proposal: { entries: { path: string }[] };
  };
  expect((await read<Binding>(page, `/projects/${shop}/library`)).binding).toBeNull();
  // App cũ nằm ngoài phạm vi: nói rõ phạm vi, bỏ hai dòng đó rồi mới xác nhận được.
  const confirm = page.getByRole("button", { name: "Confirm selection" });
  await confirm.click();
  await expect(page.getByText(/outside the supported range\. Supported: .*React 19/)).toHaveCount(2);
  const removes = page.getByRole("button", { name: "Remove", exact: true });
  await removes.first().click();
  await removes.first().click();
  await confirm.click();
  await expect(page.getByText("Selection confirmed for new requests.")).toBeVisible();
  const confirmed = (await read<Binding>(page, `/projects/${shop}/library`)).binding!;
  expect(confirmed.scopes.map((scope) => `${scope.path} ${scope.stack_id}`).sort()).toEqual([
    "apps/admin typescript",
    "apps/shop nextjs",
    "apps/shop react",
    "apps/shop typescript",
  ]);
  expect(confirmed.scopes.find((scope) => scope.stack_id === "react")?.versions.react).toBe("19.3.0");
  await inspect(page, "stacks");

  // Request mới được ghim; request tạo trước khi xác nhận thì không nhận gì.
  const pinned = await createRequest(page, shop, "After the stacks are confirmed");
  const { runId } = await seedLibrary({ kind: "library_given", requestId: pinned });
  await expect(seedLibrary({ kind: "library_given", requestId: before })).rejects.toThrow();
  // Project của người khác: trang và API đều như không tồn tại.
  await page.goto(`/projects/${foreign}/library`);
  await expect(page.getByRole("heading", { name: "Project stacks" })).toHaveCount(0);
  expect((await page.request.get(`/api/v1/projects/${foreign}/library`)).status()).toBe(404);
  type Trace = {
    attempts: {
      library: { id: string; revokedRights: boolean; tokens: number }[];
      libraryOmitted: { id: string; reason: string }[];
    }[];
  };
  const tracePath = `/projects/${shop}/stage-runs/${runId}/context`;
  const trace = (await read<Trace>(page, tracePath)).attempts[0];
  expect(trace.library.length).toBeGreaterThan(0);
  expect(trace.libraryOmitted.length).toBeGreaterThan(0);
  expect(trace.library.reduce((sum, item) => sum + item.tokens, 0)).toBeLessThanOrEqual(10000);
  const openTrace = async () => {
    await page.goto("/runs");
    await page.getByRole("combobox", { name: "Project" }).selectOption(shop);
    await page.getByRole("link", { name: "After the stacks are confirmed" }).click();
    await page
      .getByRole("list", { name: "Timeline" })
      .getByRole("listitem")
      .filter({ hasText: "Plan" })
      .first()
      .getByRole("button")
      .first()
      .click();
    await page
      .getByText(/^Context · /)
      .first()
      .click();
  };
  await openTrace();
  await expect(page.getByRole("heading", { name: "Used from Library" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Used from Knowledge" })).toBeVisible();
  await expect(page.getByText("Given to this attempt")).toBeVisible();
  await expect(page.getByText("Left out", { exact: true })).toBeVisible();
  await inspect(page, "trace");

  // Thu hồi quyền một nguồn đang được dùng: đi hết bằng bàn phím.
  const detail = await read<{ items: Item[] }>(page, `/library/releases/${library.digest}`);
  const given = new Set(trace.library.map((item) => item.id));
  const target = detail.items.find(
    (item) => given.has(item.id) && item.sources?.some((source) => source.digest && !source.revokedReason),
  )!;
  const address = `/library?${new URLSearchParams({ release: library.digest, item: target.id })}`;
  const second = await context.newPage();
  await second.goto(address);
  await expect(second.getByRole("button", { name: "Withdraw source" }).first()).toBeVisible();
  await page.goto(address);
  await page.getByRole("button", { name: "Withdraw source" }).first().focus();
  await inspect(page, "library");
  const opener = page.getByRole("button", { name: "Withdraw source" }).first();
  await opener.focus();
  await page.keyboard.press("Enter");
  const dialog = page.getByRole("dialog");
  await expect(dialog).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
  await expect(opener).toBeFocused();
  await page.keyboard.press("Enter");
  await dialog.getByLabel("Reason").selectOption("rights");
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
  await dialog.getByRole("button", { name: "Confirm withdrawal" }).focus();
  await page.keyboard.press("Enter");
  await expect(dialog.getByText("Source withdrawn.")).toBeVisible();
  await dialog.getByRole("button", { name: "Close" }).click();
  const hidden = "Content and sources are hidden because rights were withdrawn.";
  await expect(page.getByText(hidden)).toBeVisible();
  await second.reload();
  await expect(second.getByText(hidden)).toBeVisible();
  await expect(second.getByRole("button", { name: "Withdraw source" })).toHaveCount(0);
  await second.close();
  const after = (await read<{ items: Item[] }>(page, `/library/releases/${library.digest}`)).items.find(
    (item) => item.id === target.id,
  );
  expect(after).toMatchObject({ state: "revoked_rights", content: null, sources: null });
  const exported = await read<{ items: { id: string }[] }>(
    page,
    `/library/releases/${library.digest}/export`,
  );
  expect(exported.items.map((item) => item.id)).not.toContain(target.id);
  expect(
    (await read<Trace>(page, tracePath)).attempts[0].library.find((item) => item.id === target.id),
  ).toMatchObject({ revokedRights: true });
  await openTrace();
  await expect(page.getByText("Withdrawn since this attempt").first()).toBeVisible();

  // Về bản cài sẵn được; quay lại bản mang nội dung đã thu hồi thì bị từ chối kèm lý do.
  await page.goto("/workspace/agents?stage=plan&tab=history");
  await page.getByRole("button", { name: "Use the installed version" }).click();
  const useInstalled = dialog.getByRole("button", { name: "Use the installed version" });
  await dialog.getByLabel("Reason").fill("Stop using the withdrawn text");
  await useInstalled.click();
  for (let i = 0; i < 2 && (await dialog.isVisible()); i++) {
    await dialog.getByRole("checkbox").nth(i).check();
    await useInstalled.click();
  }
  await expect(dialog).toBeHidden();
  expect((await release(page, library.digest))?.active).toBe(false);
  await expect(page.getByText("Cannot roll back: Library usage rights were withdrawn.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Roll back" })).toHaveCount(0);
  expect(problems).toEqual([]);
});

test("a visitor without a session cannot read the library", async ({ page, password }) => {
  expect(password).toBeTruthy();
  for (const path of ["/library", `/projects/${foreign}/library`]) {
    await page.goto(path);
    await expect(page).toHaveURL(/\/login/);
  }
  for (const path of ["/library/releases", "/library/installed", `/projects/${foreign}/library`]) {
    expect((await page.request.get(`/api/v1${path}`)).status(), path).toBe(401);
  }
});
