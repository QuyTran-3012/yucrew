import { act, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { LocaleProvider } from "@/lib/i18n/provider";
import { ServiceNotice } from "./service-notice";

const health = vi.fn();
const client = { serviceHealth: health };
vi.mock("@/lib/studio-provider", () => ({ useStudio: () => ({ client }) }));
afterEach(() => {
  vi.useRealTimers();
  vi.clearAllMocks();
  localStorage.clear();
});

it.each([
  [
    "en",
    "The worker is not responding. New steps will wait.",
    "The service is paused and takes no new work.",
  ],
  ["vi", "Worker không phản hồi. Các bước mới sẽ chờ.", "Dịch vụ đang tạm dừng, chưa nhận việc mới."],
])("shows both warnings and recovery in %s, retaining state on failure", async (locale, worker, paused) => {
  localStorage.setItem("aegisflow.locale", locale);
  vi.useFakeTimers();
  health
    .mockResolvedValueOnce({ worker: "lost", servicePaused: true, lastSeenAt: null })
    .mockRejectedValueOnce(new Error())
    .mockResolvedValue({ worker: "ok", servicePaused: false, lastSeenAt: null });
  render(
    <LocaleProvider>
      <ServiceNotice />
    </LocaleProvider>,
  );
  await act(async () => {});
  expect(screen.getByRole("status")).toHaveTextContent(worker);
  expect(screen.getByRole("status")).toHaveTextContent(paused);
  await act(async () => {
    await vi.advanceTimersByTimeAsync(15000);
  });
  expect(screen.getByRole("status")).toHaveTextContent(worker);
  await act(async () => {
    await vi.advanceTimersByTimeAsync(15000);
  });
  expect(screen.queryByRole("status")).not.toBeInTheDocument();
});

it("does not poll while hidden and polls on visibility and stops on unmount", async () => {
  vi.useFakeTimers();
  health.mockResolvedValue({ worker: "never", servicePaused: false, lastSeenAt: null });
  const visibility = vi.spyOn(document, "visibilityState", "get");
  visibility.mockReturnValue("hidden");
  const view = render(
    <LocaleProvider>
      <ServiceNotice />
    </LocaleProvider>,
  );
  await act(async () => {
    await vi.advanceTimersByTimeAsync(30000);
  });
  expect(health).not.toHaveBeenCalled();
  visibility.mockReturnValue("visible");
  await act(async () => {
    document.dispatchEvent(new Event("visibilitychange"));
  });
  expect(health).toHaveBeenCalledTimes(1);
  expect(screen.getByRole("status")).toHaveTextContent("The worker is not responding");
  view.unmount();
  await act(async () => {
    await vi.advanceTimersByTimeAsync(30000);
  });
  expect(health).toHaveBeenCalledTimes(1);
  visibility.mockRestore();
});

it("keeps one request in flight and refreshes when visible again", async () => {
  vi.useFakeTimers();
  let resolve!: (value: { worker: "ok"; servicePaused: boolean; lastSeenAt: null }) => void;
  health
    .mockReturnValueOnce(
      new Promise((done) => {
        resolve = done;
      }),
    )
    .mockResolvedValue({ worker: "ok", servicePaused: false, lastSeenAt: null });
  const view = render(
    <LocaleProvider>
      <ServiceNotice />
    </LocaleProvider>,
  );
  await act(async () => {
    await vi.advanceTimersByTimeAsync(30000);
    document.dispatchEvent(new Event("visibilitychange"));
  });
  expect(health).toHaveBeenCalledTimes(1);
  await act(async () => {
    resolve({ worker: "ok", servicePaused: false, lastSeenAt: null });
  });
  expect(health).toHaveBeenCalledTimes(2);
  view.unmount();
});
