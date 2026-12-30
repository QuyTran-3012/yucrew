import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import type { MessageKey } from "./en";
import { LocaleProvider, useLocale, useT } from "./provider";
import { ErrorDescription } from "@/features/runs/error-description";
function Sample() {
  const { setLocale } = useLocale();
  const t = useT();
  return (
    <>
      <button onClick={() => setLocale("vi")}>Switch</button>
      <p>{t("pendingCount", { count: 2 })}</p>
    </>
  );
}
it("switches for the session when storage is blocked and chooses plural", () => {
  vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
    throw Error("blocked");
  });
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
    throw Error("blocked");
  });
  render(
    <LocaleProvider>
      <Sample />
    </LocaleProvider>,
  );
  expect(screen.getByText("2 approvals")).toBeInTheDocument();
  fireEvent.click(screen.getByText("Switch"));
  expect(screen.getByText("2 phê duyệt")).toBeInTheDocument();
  vi.restoreAllMocks();
});
it("keeps a session choice when only storage writes are blocked", () => {
  localStorage.clear();
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
    throw Error("blocked");
  });
  render(
    <LocaleProvider>
      <Sample />
    </LocaleProvider>,
  );
  fireEvent.click(screen.getByText("Switch"));
  expect(screen.getByText("2 phê duyệt")).toBeInTheDocument();
  vi.restoreAllMocks();
});

it("translates invalid descriptions and falls back for unfamiliar API values in both languages", () => {
  localStorage.clear();
  function Messages() {
    const { setLocale } = useLocale();
    const t = useT();
    return (
      <>
        <button onClick={() => setLocale("en")}>English</button>
        <button onClick={() => setLocale("vi")}>Vietnamese</button>
        <p>{t("runs.block.invalid_description")}</p>
        <p>{t(`runs.block.${"future_reason"}` as MessageKey)}</p>
      </>
    );
  }
  render(
    <LocaleProvider>
      <Messages />
    </LocaleProvider>,
  );
  fireEvent.click(screen.getByText("English"));
  expect(screen.getByText("Enter a valid description.")).toBeVisible();
  expect(screen.getByText("Unknown value: future_reason")).toBeVisible();
  fireEvent.click(screen.getByText("Vietnamese"));
  expect(screen.getByText("Hãy nhập mô tả hợp lệ.")).toBeVisible();
  expect(screen.getByText("Giá trị không xác định: future_reason")).toBeVisible();
});

it.each(["en", "vi"] as const)("describes a missing sandbox environment in %s", (locale) => {
  localStorage.setItem("aegisflow.locale", locale);
  render(
    <LocaleProvider>
      <ErrorDescription kind="environment_missing" />
    </LocaleProvider>,
  );
  expect(
    screen.getByText(
      locale === "en"
        ? /sandbox lacks a tool or library.*tests need.*code wasn't judged.*add it to the sandbox image.*change the plan's test suite.*retry/i
        : /sandbox thiếu công cụ hoặc thư viện.*bộ kiểm thử.*mã chưa được đánh giá.*thêm.*ảnh sandbox.*đổi bộ kiểm thử.*thử lại/i,
    ),
  ).toBeInTheDocument();
});
