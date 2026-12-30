import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Locator, type Page } from "@playwright/test";

const longTitle =
  "Cải thiện khả năng đọc và rà soát kế hoạch thay đổi với nội dung tiếng Việt đầy đủ dấu trên màn hình có chiều rộng giới hạn";
const pages = [
  { route: "/projects/new", name: "new project", ready: /New project|Dự án mới/, longTitle: false },
  {
    route: "/workspace/runtime",
    name: "runtime",
    ready: /Accounts & models|Tài khoản & model/,
    longTitle: false,
  },
  { route: "/cost?range=all", name: "cost", ready: /Cost|Chi phí/, longTitle: false },
  { route: "/overview", name: "overview", ready: /Overview|Tổng quan/, longTitle: false },
  { route: "/requests", name: "requests", ready: /Requests & plans|Yêu cầu & plan/, longTitle: true },
  { route: "/requests/REQ-071", name: "request detail", ready: /REQ-071/, longTitle: true },
  { route: "/requests?new=1", name: "new request dialog", ready: "New request", longTitle: false },
  { route: "/runs/REQ-071", name: "run detail", ready: /REQ-071/, longTitle: true },
  { route: "/approvals", name: "approvals", ready: /(Plan|Kế hoạch) · REQ-071.*v2/, longTitle: true },
  {
    route: "/approvals/AP-PLAN-1",
    name: "plan approval",
    ready: /Approve plan v2|Duyệt kế hoạch v2/,
    longTitle: true,
  },
  { route: "/approvals/AP-DESIGN-1", name: "design approval", ready: /REQ-074/, longTitle: false },
  { route: "/approvals/AP-PR-1", name: "pull request approval", ready: /REQ-075/, longTitle: false },
  { route: "/workspace/repositories", name: "repositories", ready: /example\/notes/, longTitle: false },
  {
    route: "/workspace/repositories/repository-1?project=fixture-workspace",
    name: "repository detail",
    ready: /example\/notes/,
    longTitle: false,
  },
] as const;

async function expectVisibleFocus(page: Page) {
  const visible = await page.locator(":focus").evaluate((element) => {
    const style = getComputedStyle(element);
    return (
      (Number.parseFloat(style.outlineWidth) > 0 && style.outlineStyle !== "none") ||
      style.boxShadow !== "none"
    );
  });
  expect(visible).toBe(true);
}

async function tabUntil(page: Page, target: Locator) {
  for (let presses = 0; presses < 40; presses += 1) {
    await page.keyboard.press("Tab");
    await expect(page.locator(":focus")).toHaveCount(1);
    await expectVisibleFocus(page);
    if (await target.evaluate((element) => document.activeElement === element)) return;
  }
  throw new Error("The keyboard path did not reach its target within 40 Tab presses.");
}

test.beforeEach(async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.route("**/*", (route) => {
    const url = new URL(route.request().url());
    return ["127.0.0.1", "localhost"].includes(url.hostname) ? route.continue() : route.abort();
  });
});

for (const locale of ["en", "vi"] as const) {
  for (const pageDefinition of pages) {
    test(`${pageDefinition.name} is accessible in ${locale}`, async ({ page }) => {
      const consoleErrors: string[] = [];
      await page.addInitScript((value) => localStorage.setItem("aegisflow.locale", value), locale);
      page.on("console", (message) => {
        if (message.type() === "error") consoleErrors.push(message.text());
      });
      page.on("pageerror", (error) => consoleErrors.push(error.message));

      await page.goto(pageDefinition.route);
      await expect(page.locator("html")).toHaveAttribute("lang", locale);
      if (pageDefinition.route === "/requests?new=1") {
        await expect(page.getByRole("dialog")).toBeVisible();
      } else if (pageDefinition.route === "/approvals") {
        await expect(page.getByRole("link", { name: pageDefinition.ready })).toBeVisible();
      } else if (pageDefinition.route === "/approvals/AP-PLAN-1") {
        await expect(page.getByRole("button", { name: pageDefinition.ready })).toBeVisible();
      } else if (pageDefinition.route === "/workspace/repositories") {
        await expect(page.getByText(pageDefinition.ready).first()).toBeVisible();
        // Nút thêm repository mờ tới khi có danh sách project: đo màu lúc nó đang đổi sẽ ra kết quả sai.
        await expect(page.locator("main button[aria-haspopup=dialog]").first()).toBeEnabled();
      } else if (pageDefinition.route.startsWith("/workspace/repositories/")) {
        await expect(page.getByRole("heading", { name: pageDefinition.ready })).toBeVisible();
      } else {
        await expect(page.getByRole("heading", { name: pageDefinition.ready })).toBeVisible();
      }
      if (pageDefinition.route === "/overview")
        await expect(page.getByRole("link", { name: /REQ-071/ }).first()).toBeVisible();
      if (pageDefinition.route === "/approvals/AP-DESIGN-1")
        await expect(
          page.getByRole("button", { name: locale === "en" ? "Open preview" : "Mở bản xem thử" }),
        ).toBeVisible();
      if (pageDefinition.longTitle)
        await expect(page.getByText(longTitle, { exact: false }).first()).toBeVisible();

      const accessibility = await new AxeBuilder({ page }).analyze();
      expect(
        accessibility.violations.filter((violation) =>
          ["serious", "critical"].includes(violation.impact ?? ""),
        ),
        `${pageDefinition.name} ${locale}`,
      ).toEqual([]);
      expect(
        await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
        `${pageDefinition.name} ${locale}`,
      ).toBe(true);
      const motion = await page.evaluate(() =>
        [...document.querySelectorAll<HTMLElement>("*")].flatMap((element) => {
          const style = getComputedStyle(element);
          return [...style.animationDuration.split(","), ...style.transitionDuration.split(",")].map(
            (value) => Number.parseFloat(value) || 0,
          );
        }),
      );
      expect(Math.max(0, ...motion), `${pageDefinition.name} ${locale}`).toBeLessThanOrEqual(0.001);
      expect(consoleErrors, `${pageDefinition.name} ${locale}`).toEqual([]);
    });
  }
}

test("keyboard review path keeps focus visible and restores dialog focus", async ({ page }) => {
  await page.goto("/overview");
  const approvalsLink = page.getByRole("link", { name: /^Approvals/ }).first();
  await tabUntil(page, approvalsLink);
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/\/approvals$/);
  await expect(page.getByRole("link", { name: /Plan · REQ-071.*v2/ })).toBeVisible();

  const requestApproval = page.getByRole("link", { name: /Plan · REQ-071.*v2/ });
  await tabUntil(page, requestApproval);
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/\/approvals\/AP-PLAN-1$/);

  const comment = page.getByLabel("Comment", { exact: true });
  await tabUntil(page, comment);
  await page.keyboard.type("Needs a clearer acceptance criterion");
  await page.keyboard.press("Tab");
  const requestChanges = page.getByRole("button", { name: "Request changes", exact: true });
  await expect(requestChanges).toBeFocused();
  await expectVisibleFocus(page);
  await page.keyboard.press("Enter");
  await expect(page.getByRole("status").filter({ hasText: "Decision recorded" })).toBeFocused();

  await page.goto("/requests?new=1");
  const dialog = page.getByRole("dialog");
  await expect(dialog).toBeVisible();
  for (let presses = 0; presses < 12; presses += 1) {
    await page.keyboard.press("Tab");
    await expect(dialog.locator(":focus")).toHaveCount(1);
  }
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
  await expect(page.getByRole("button", { name: "New request", exact: true })).toBeFocused();
});

for (const locale of ["en", "vi"] as const) {
  test(`Pause all dialog is accessible in ${locale}`, async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.addInitScript((value) => localStorage.setItem("aegisflow.locale", value), locale);
    await page.goto("/requests");
    const trigger = page.getByRole("button", { name: /Pause all|Tạm dừng tất cả/ });
    await trigger.click();
    const dialog = page.getByRole("dialog");
    await expect(dialog).toBeVisible();
    expect(
      (await new AxeBuilder({ page }).analyze()).violations.filter((item) =>
        ["serious", "critical"].includes(item.impact ?? ""),
      ),
    ).toEqual([]);
    await page.keyboard.press("Escape");
    await expect(dialog).toBeHidden();
    await expect(trigger).toBeFocused();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  });
}

for (const locale of ["en", "vi"] as const) {
  for (const action of ["actual", "whole"] as const) {
    test(`reconciliation ${action} dialog is accessible in ${locale}`, async ({ page }) => {
      await page.setViewportSize({ width: 1024, height: 768 });
      await page.addInitScript((value) => {
        localStorage.setItem("aegisflow.locale", value);
        if (!localStorage.getItem("aegisflow-studio-fixture"))
          localStorage.setItem("aegisflow-studio-fixture", "invalid");
      }, locale);
      await page.goto("/overview");
      await expect(page.getByRole("heading", { name: /Overview|Tổng quan/ })).toBeVisible();
      await page.waitForFunction(
        () => localStorage.getItem("aegisflow-studio-fixture")?.startsWith("{") ?? false,
      );
      await page.evaluate(() => {
        const key = "aegisflow-studio-fixture";
        const data = JSON.parse(localStorage.getItem(key)!);
        for (const item of data.projects[0].attempts) item.pendingTokens = null;
        const attempt = data.projects[0].attempts.find((item: { endedAt: string | null }) => item.endedAt);
        attempt.pendingTokens = 123;
        attempt.reservedTokens = 123;
        localStorage.setItem(key, JSON.stringify(data));
      });
      await page.goto("/cost");
      await page.getByRole("tab", { name: /Reconciliation|Đối soát/ }).click();
      const label =
        action === "actual"
          ? /Enter actual tokens|Nhập số token thực tế/
          : /Accept held amount|Nhận toàn bộ số đang giữ/;
      const trigger = page.getByRole("button", { name: label }).first();
      await trigger.click();
      await expect(page.getByRole("dialog")).toBeVisible();
      const result = await new AxeBuilder({ page }).analyze();
      expect(
        result.violations.filter((violation) => ["serious", "critical"].includes(violation.impact ?? "")),
      ).toEqual([]);
      await page.keyboard.press("Escape");
      await expect(trigger).toBeFocused();
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    });
  }
}

// Tab đóng bị ẩn nên axe chỉ thấy tab đang mở: mở từng tab rồi mới quét.
for (const route of [
  "/approvals/AP-PLAN-1",
  "/approvals/AP-DESIGN-1",
  "/approvals/AP-PR-1",
  "/runs/REQ-071",
  "/workspace/runtime",
  "/cost?range=all",
]) {
  test(`every tab of ${route} is accessible and fits`, async ({ page }) => {
    for (const width of [1440, 390]) {
      await page.setViewportSize({ width, height: 900 });
      await page.goto(route);
      const tabs = page.getByRole("main").getByRole("tablist").first().getByRole("tab");
      await expect(tabs.first()).toBeVisible();
      const count = await tabs.count();
      expect(count).toBeGreaterThan(1);
      for (let index = 0; index < count; index += 1) {
        await tabs.nth(index).click();
        await expect(tabs.nth(index)).toHaveAttribute("aria-selected", "true");
        await expect(page.getByRole("tabpanel").first()).toBeVisible();
        const { violations } = await new AxeBuilder({ page }).analyze();
        const where = `${width} tab ${index}`;
        expect(violations.map((item) => `${where} ${item.id}: ${item.nodes[0]?.target}`)).toEqual([]);
        const overflow = await page.evaluate(
          () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
        );
        expect(overflow, where).toBeLessThanOrEqual(0);
      }
    }
  });
}

const consolePages = [
  {
    route: "/workspace/runtime",
    title: ["Accounts & models", "Tài khoản & model"],
    action: /Add account|Thêm tài khoản/,
    role: "button",
  },
  {
    route: "/workspace/assignments",
    title: ["Assignments", "Phân công"],
    action: /^Change:|^Đổi:/,
    role: "button",
  },
  { route: "/workspace/skills", title: ["Skills", "Skill"], action: /By stack|Theo stack/, role: "tab" },
  {
    route: "/library",
    title: ["Library", "Library"],
    action: /Search library|Tìm trong thư viện/,
    role: "searchbox",
  },
  {
    route: "/admin/settings",
    title: ["Settings", "Cài đặt"],
    action: /Edit language and time zone|Sửa ngôn ngữ và múi giờ/,
    role: "button",
  },
  {
    route: "/admin/settings",
    title: ["Settings", "Cài đặt"],
    action: /Edit Manager limits|Sửa giới hạn Manager/,
    role: "button",
  },
  { route: "/cost", title: ["Cost", "Chi phí"], action: /Reconciliation|Đối soát/, role: "tab" },
  {
    route: "/admin/system",
    title: ["Docker & system", "Docker & hệ thống"],
    action: /Review and clean|Xem và dọn/,
    role: "button",
  },
  {
    route: "/manager",
    title: ["Manager", "Manager"],
    action: /Change token limits in Cost|Đổi hạn mức token ở Cost/,
    role: "link",
  },
] as const;

for (const locale of ["en", "vi"] as const) {
  for (const width of [375, 1440]) {
    for (const definition of consolePages) {
      test(`${definition.route} ${definition.action.source} keyboard and Ask Manager at ${width} (${locale})`, async ({
        page,
      }) => {
        await page.setViewportSize({ width, height: 900 });
        await page.addInitScript((value) => localStorage.setItem("aegisflow.locale", value), locale);
        await page.goto(definition.route);
        const title = definition.title[locale === "vi" ? 1 : 0];
        await expect(page.getByRole("heading", { level: 1, name: title, exact: true })).toBeVisible();
        await expect(page.locator(`nav a[href="${definition.route}"]`)).toContainText(title);
        await expect(
          page.getByRole("navigation", { name: locale === "vi" ? "Đường dẫn" : "Breadcrumb" }),
        ).toHaveText(title);
        const action = page.getByRole("main").getByRole(definition.role, { name: definition.action }).first();
        await expect(action).toBeVisible();
        if (definition.role === "tab") {
          const selected = page.getByRole("main").getByRole("tab", { selected: true }).first();
          for (let count = 0; count < 160; count += 1) {
            await page.keyboard.press("Tab");
            if (await selected.evaluate((element) => document.activeElement === element)) break;
          }
          await expect(selected).toBeFocused();
          await page.keyboard.press("ArrowRight");
        } else {
          for (let count = 0; count < 160; count += 1) {
            await page.keyboard.press("Tab");
            if (await action.evaluate((element) => document.activeElement === element)) break;
          }
        }
        await expect(action).toBeFocused();
        if (definition.role === "searchbox") {
          await page.keyboard.type("TypeScript");
          await expect(action).toHaveValue("TypeScript");
        } else {
          await page.keyboard.press("Enter");
          if (definition.role === "tab") await expect(action).toHaveAttribute("aria-selected", "true");
          else if (definition.role === "button") await expect(page.getByRole("dialog")).toBeVisible();
          else await expect(page).toHaveURL(/\/cost/);
        }
        await page.goto(definition.route);
        await expect(
          page.getByRole("main").getByRole(definition.role, { name: definition.action }).first(),
        ).toBeVisible();
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
        const before = (await new AxeBuilder({ page }).analyze()).violations.filter((item) =>
          ["serious", "critical"].includes(item.impact ?? ""),
        );
        expect(before).toEqual([]);
        const ask = page.getByRole("button", { name: "Ask Manager", exact: true });
        for (let count = 0; count < 160; count += 1) {
          await page.keyboard.press("Tab");
          if (await ask.evaluate((element) => document.activeElement === element)) break;
        }
        await expect(ask).toBeFocused();
        await page.keyboard.press("Enter");
        await expect(page.getByRole("region", { name: "Ask Manager" })).toBeVisible();
        const violations = (await new AxeBuilder({ page }).analyze()).violations.filter((item) =>
          ["serious", "critical"].includes(item.impact ?? ""),
        );
        expect(violations).toEqual([]);
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
      });
    }
  }
}

const otherMockupPages = [
  { route: "/overview", title: ["Overview", "Tổng quan"] },
  { route: "/workspace/repositories", title: ["Repositories", "Kho mã"] },
  { route: "/requests", title: ["Requests & plans", "Yêu cầu & plan"] },
  { route: "/runs", title: ["Runs & traces", "Lượt chạy"] },
  { route: "/approvals", title: ["Approvals", "Phê duyệt"] },
  { route: "/knowledge", title: ["Knowledge & rules", "Kiến thức & quy tắc"] },
] as const;

for (const locale of ["en", "vi"] as const) {
  for (const definition of [
    ...consolePages.filter((item) => item.action.source !== "Edit Manager limits|Sửa giới hạn Manager"),
    ...otherMockupPages,
  ]) {
    test(`menu opens ${definition.route} with matching title and breadcrumb (${locale})`, async ({
      page,
    }) => {
      await page.addInitScript((value) => localStorage.setItem("aegisflow.locale", value), locale);
      await page.goto("/overview");
      const title = definition.title[locale === "vi" ? 1 : 0];
      const link = page.locator(`nav a[href="${definition.route}"]`);
      await expect(link).toContainText(title);
      await link.click();
      await expect.poll(() => new URL(page.url()).pathname).toBe(definition.route);
      await expect(page.getByRole("heading", { level: 1, name: title, exact: true })).toBeVisible();
      await expect(
        page.getByRole("navigation", { name: locale === "vi" ? "Đường dẫn" : "Breadcrumb" }),
      ).toHaveText(title);
    });
  }
}
