import { expect, test } from "@playwright/test";

const locales = ["en", "vi"] as const;
const pages = ["/overview", "/requests", "/runs", "/approvals", "/workspace/repositories"] as const;

const text = {
  en: {
    loading: "Loading",
    empty: "Nothing here yet",
    error: "Something went wrong",
    retry: "Try again",
    offline: "Offline",
    stale: "Syncing updated data",
    lastSynced: "Last synced",
    noBinding: "No repository connected. Add an existing GitHub repository to this project.",
    repositoryError: "Could not load repositories for",
    create: "Create request",
    pause: "Pause",
    cancel: "Cancel request",
    simulate: "Simulate next step",
    addRepository: "Add repository",
    approve: "Approve plan v2",
    requestChanges: "Request changes",
    resultUnknown: "Result unknown, check again. Retry with the same intent after checking.",
    retryIntent: "Retry same intent",
  },
  vi: {
    loading: "Đang tải",
    empty: "Chưa có nội dung",
    error: "Đã xảy ra lỗi",
    retry: "Thử lại",
    offline: "Mất kết nối",
    stale: "Đang đồng bộ dữ liệu mới",
    lastSynced: "Đồng bộ lần cuối",
    noBinding: "Chưa kết nối kho mã. Hãy thêm một kho GitHub có sẵn cho dự án này.",
    repositoryError: "Không tải được kho mã của",
    create: "Tạo yêu cầu",
    pause: "Tạm dừng",
    cancel: "Hủy yêu cầu",
    simulate: "Mô phỏng bước tiếp theo",
    addRepository: "Thêm kho mã",
    approve: "Duyệt kế hoạch v2",
    requestChanges: "Yêu cầu sửa",
    resultUnknown: "Chưa rõ kết quả, hãy kiểm tra lại. Sau khi kiểm tra, thử lại với cùng ý định.",
    retryIntent: "Thử lại cùng ý định",
  },
} as const;

for (const locale of locales) {
  for (const route of pages) {
    test(`loading state is visible on ${route} (${locale})`, async ({ page }) => {
      await page.addInitScript((value) => localStorage.setItem("aegisflow.locale", value), locale);
      await page.goto(`${route}?scenario=loading`);
      await expect(page.locator("html")).toHaveAttribute("lang", locale);
      await expect(page.getByRole("status", { name: text[locale].loading })).toBeVisible();
    });

    test(`empty state is actionable on ${route} (${locale})`, async ({ page }) => {
      await page.addInitScript((value) => localStorage.setItem("aegisflow.locale", value), locale);
      await page.goto(`${route}?scenario=empty`);
      await expect(page.locator("html")).toHaveAttribute("lang", locale);
      if (route === "/overview") {
        await expect(
          page.getByText(
            locale === "en" ? "There are no requests in this project yet." : "Dự án này chưa có yêu cầu nào.",
            { exact: true },
          ),
        ).toBeVisible();
        await expect(
          page.getByRole("link", { name: locale === "en" ? "New request" : "Tạo yêu cầu" }),
        ).toBeVisible();
      } else if (route === "/workspace/repositories") {
        await expect(page.getByText(text[locale].noBinding, { exact: true })).toHaveCount(3);
        await expect(page.getByRole("button", { name: text[locale].addRepository })).toBeVisible();
      } else if (route === "/requests") {
        await page.getByRole("button", { name: locale === "en" ? "New request" : "Yêu cầu mới" }).click();
        await expect(page.getByRole("dialog")).toBeVisible();
      } else {
        await expect(page.getByText(text[locale].empty, { exact: true })).toBeVisible();
        await expect(page.getByRole("button", { name: text[locale].retry, exact: true })).toBeVisible();
      }
    });

    test(`error state has a retry action on ${route} (${locale})`, async ({ page }) => {
      await page.addInitScript((value) => localStorage.setItem("aegisflow.locale", value), locale);
      await page.goto(`${route}?scenario=error`);
      await expect(page.locator("html")).toHaveAttribute("lang", locale);
      if (route === "/workspace/repositories") {
        await expect(page.getByText(new RegExp(text[locale].repositoryError))).toHaveCount(3);
        await expect(page.getByRole("button", { name: text[locale].retry, exact: true })).toHaveCount(3);
      } else {
        await expect(page.getByText(text[locale].error, { exact: true })).toBeVisible();
        await expect(page.getByRole("button", { name: text[locale].retry, exact: true })).toBeVisible();
      }
    });
  }

  test(`offline and stale states lock every write (${locale})`, async ({ page }) => {
    await page.addInitScript((value) => localStorage.setItem("aegisflow.locale", value), locale);
    for (const scenario of ["offline", "stale"] as const) {
      await page.goto(`/requests/REQ-072?scenario=${scenario}`);
      await expect(page.getByRole("heading", { name: /REQ-072/ })).toBeVisible();
      await expect(page.getByRole("button", { name: text[locale].pause, exact: true })).toBeDisabled();
      await expect(page.getByRole("button", { name: text[locale].cancel, exact: true })).toBeDisabled();
      await expect(page.getByRole("button", { name: text[locale].simulate, exact: true })).toBeDisabled();

      await page.goto(`/requests?new=1&scenario=${scenario}`);
      await expect(
        page.getByRole("dialog").getByRole("button", { name: text[locale].create, exact: true }),
      ).toBeDisabled();

      await page.goto(`/approvals/AP-PLAN-1?scenario=${scenario}`);
      await expect(page.getByRole("button", { name: text[locale].approve, exact: true })).toBeDisabled();
      await expect(
        page.getByRole("button", { name: text[locale].requestChanges, exact: true }),
      ).toBeDisabled();

      await page.goto(`/workspace/repositories?scenario=${scenario}`);
      await expect(
        page.getByRole("button", { name: text[locale].addRepository, exact: true }),
      ).toBeDisabled();
    }
  });

  test(`offline and stale show the last sync on every page (${locale})`, async ({ page }) => {
    await page.addInitScript((value) => localStorage.setItem("aegisflow.locale", value), locale);
    for (const scenario of ["offline", "stale"] as const)
      for (const route of pages) {
        await page.goto(`${route}?scenario=${scenario}`);
        await expect(page.getByText(text[locale][scenario], { exact: true })).toBeVisible();
        await expect(page.getByText(new RegExp(text[locale].lastSynced))).toBeVisible();
      }
  });

  test(`lost response offers retry with the same intent (${locale})`, async ({ page }) => {
    await page.addInitScript((value) => localStorage.setItem("aegisflow.locale", value), locale);
    await page.goto("/approvals/AP-PLAN-1?scenario=lost-response");
    await expect(page.getByRole("button", { name: text[locale].approve, exact: true })).toBeVisible();
    await page.getByRole("button", { name: text[locale].approve, exact: true }).click();
    await expect(page.getByRole("status").filter({ hasText: text[locale].resultUnknown })).toBeVisible();
    await expect(page.getByRole("button", { name: text[locale].retryIntent, exact: true })).toBeVisible();
  });
}
