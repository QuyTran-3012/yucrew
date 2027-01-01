import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import { LocaleProvider } from "@/lib/i18n/provider";
import { StudioProvider } from "@/lib/studio-provider";
import { createHarness } from "@/lib/fixture/test-harness";
import { validateSnapshot, validationErrors } from "@/lib/fixture/validation";
import { LibraryRestart } from "./library-restart";

it.each(["en", "vi"])("locks unavailable import and recreates with fresh approval in %s", async (locale) => {
  localStorage.setItem("aegisflow.locale", locale);
  const h = createHarness({ scenario: "outside-stack" });
  const initial = await h.client.snapshot(h.projectId);
  const stored = { ...initial, receipts: [] };
  delete stored.knowledgeWaiting;
  expect(validateSnapshot(stored), validationErrors()).toBe(true);
  const gate = initial.gates.find((g) => g.gateRunId === "AP-PLAN-1")!;
  expect(
    (
      await h.client.decide({
        projectId: h.projectId,
        requestId: gate.requestId,
        gateRunId: gate.gateRunId,
        gate: "plan",
        revision: gate.revision,
        etag: gate.etag,
        digest: gate.digest,
        decision: "approve",
        outsideStackChoice: "wait",
        idempotencyKey: "stop",
      })
    ).kind,
  ).toBe("recorded");
  const stopped = (await h.client.snapshot(h.projectId)).requests.find(
    (r) => r.data.request_id === gate.requestId,
  )!;
  expect(stopped.data.status).toBe("cancelled");
  expect(stopped.outsideStackChoice?.choice).toBe("wait");
  const spy = vi.spyOn(h.client, "recreateWithLibrary");
  const mount = (canImportLibrary: boolean) => (
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <LibraryRestart request={{ ...stopped, canImportLibrary }} />
      </StudioProvider>
    </LocaleProvider>
  );
  const view = render(mount(false));
  const button = await screen.findByRole("button", {
    name: /Create again with the new Library|Tạo lại với Library mới/i,
  });
  expect(button).toBeDisabled();
  expect(screen.getByText(/cannot import Library content|chưa nhập được nội dung Library/i)).toBeVisible();
  expect(spy).not.toHaveBeenCalled();
  view.rerender(mount(true));
  await userEvent.click(button);
  expect(await screen.findByRole("link", { name: /Open the new request|Mở yêu cầu mới/i })).toBeVisible();
  expect(spy).toHaveBeenCalledTimes(1);
});
