import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeAll, expect, it, vi } from "vitest";
import { LocaleProvider } from "@/lib/i18n/provider";
import { StudioProvider } from "@/lib/studio-provider";
import { createHarness } from "@/lib/fixture/test-harness";
import { ApprovalDetail } from "./approval-detail";

beforeAll(() => {
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  );
});

it.each(["en", "vi"])("requires a stack choice on the plan page in %s", async (locale) => {
  localStorage.setItem("aegisflow.locale", locale);
  const h = createHarness({ scenario: "outside-stack" });
  const spy = vi.spyOn(h.client, "decide");
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <ApprovalDetail id="AP-PLAN-1" />
      </StudioProvider>
    </LocaleProvider>,
  );
  const proceed = await screen.findByRole("radio", { name: /Proceed and add later|Làm luôn, bổ sung sau/i });
  const button = screen.getByRole("button", { name: /Approve plan|Duyệt kế hoạch/i });
  expect(button).toBeDisabled();
  expect(screen.getByRole("heading", { level: 2, name: /vue 2/i })).toBeVisible();
  await userEvent.click(proceed);
  expect(button).toBeEnabled();
  await userEvent.click(button);
  expect(spy).toHaveBeenCalledWith(expect.objectContaining({ outsideStackChoice: "continue" }));
});
