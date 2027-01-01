import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import FirstRunPage, { firstRunErrorMessages, firstRunReasonMessages } from "./first-run";
import type { FirstRunView } from "@/lib/studio-client";

type MockClient = { firstRun: ReturnType<typeof vi.fn>; changeFirstRun: ReturnType<typeof vi.fn> };
const mocks = vi.hoisted(() => ({
  client: null as MockClient | null,
  writable: true,
  locale: "vi" as "vi" | "en",
}));
vi.mock("@/lib/studio-provider", () => ({ useStudio: () => ({ client: mocks.client }) }));
vi.mock("@/components/async-state", () => ({ useWritable: () => mocks.writable }));
vi.mock("@/lib/i18n/provider", () => ({ useLocale: () => ({ locale: mocks.locale }) }));

const reasons = [
  "recovery_not_confirmed",
  "machine_status_unavailable",
  "machine_status_stale",
  "machine_tool_unavailable",
  "machine_storage_unknown",
  "machine_storage_low",
  "worker_lost",
  "worker_never",
  "service_paused",
  "run_mode_not_chosen",
  "real_execution_off",
  "trial_mode",
  "no_enabled_cli",
  "no_usable_cli",
  "repository_not_connected",
  "first_request_not_sent",
  "left_for_later",
];
const view = (changes: Partial<FirstRunView> = {}): FirstRunView =>
  ({
    mode: null,
    recoveryConfirmed: false,
    recoveryReminder: true,
    skippedSteps: [],
    closed: false,
    dailyTokenLimit: 2_000_000,
    revision: 0,
    etag: '"first-run-0"',
    steps: [
      { id: "recovery_file", state: "current", reason: "recovery_not_confirmed" },
      { id: "machine", state: "waiting", reason: "machine_status_unavailable" },
      { id: "run_mode", state: "waiting", reason: "run_mode_not_chosen" },
      { id: "coding_cli", state: "waiting", reason: "no_enabled_cli" },
      { id: "repository", state: "waiting", reason: "repository_not_connected" },
      { id: "first_request", state: "waiting", reason: "first_request_not_sent" },
    ],
    ...changes,
  }) as FirstRunView;

beforeEach(() => {
  mocks.locale = "vi";
  mocks.writable = true;
  mocks.client = {
    firstRun: vi.fn().mockResolvedValue(view()),
    changeFirstRun: vi.fn().mockResolvedValue(view({ mode: "trial", revision: 1, etag: '"first-run-1"' })),
  };
});

describe("first run guide", () => {
  it("renders six API steps and persists recovery confirmation using revision and idempotency", async () => {
    mocks.client!.changeFirstRun.mockResolvedValue(
      view({ mode: "trial", revision: 1, etag: '"first-run-1"' }),
    );
    render(<FirstRunPage />);
    expect(await screen.findByRole("heading", { name: "Chọn cách bắt đầu" })).toBeInTheDocument();
    expect(within(screen.getByRole("navigation")).getAllByRole("button")).toHaveLength(6);
    fireEvent.click(screen.getByRole("button", { name: "Dùng thử" }));
    await waitFor(() => expect(mocks.client!.changeFirstRun).toHaveBeenCalledTimes(1));
    fireEvent.click(await screen.findByRole("checkbox", { name: /Tôi đã cất/ }));
    await waitFor(() => expect(mocks.client!.changeFirstRun).toHaveBeenCalledTimes(2));
    expect(mocks.client!.changeFirstRun.mock.calls[1][0]).toEqual(
      expect.objectContaining({
        revision: 1,
        etag: '"first-run-1"',
        recoveryConfirmed: true,
        idempotencyKey: expect.any(String),
      }),
    );
  });

  it("shows every API reason, trial and real choices, skip, close and reminder", async () => {
    for (const reason of reasons) {
      mocks.client!.firstRun.mockResolvedValue(
        view({
          mode: "trial",
          steps: view().steps.map((step, index: number) =>
            index === 0 ? { ...step, reason, state: "current" } : step,
          ),
        }),
      );
      const { unmount } = render(<FirstRunPage />);
      const message = firstRunReasonMessages[reason as keyof typeof firstRunReasonMessages];
      expect(await screen.findByText(message)).toBeTruthy();
      unmount();
    }
    mocks.client!.firstRun.mockResolvedValue(view());
    render(<FirstRunPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Dùng thử" }));
    expect(screen.getByText(/Không gọi model/)).toBeInTheDocument();
    expect(screen.getByText(/lời nhắc này sẽ còn/)).toBeInTheDocument();
  });

  it("keeps real execution gated by the API and records skip and close", async () => {
    const gated = view({
      mode: "real",
      steps: view().steps.map((step, index: number) =>
        index === 2
          ? { ...step, state: "current", reason: "real_execution_off" }
          : { ...step, state: "waiting" },
      ),
    });
    mocks
      .client!.changeFirstRun.mockResolvedValueOnce(gated)
      .mockResolvedValueOnce(view({ mode: "real", skippedSteps: [3] }))
      .mockResolvedValueOnce(view({ mode: "real", closed: true }));
    render(<FirstRunPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Thiết lập để làm việc thật" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Chạy thật đang tắt");
    fireEvent.click(screen.getByRole("button", { name: "Để sau" }));
    await waitFor(() => expect(mocks.client!.changeFirstRun).toHaveBeenCalledTimes(2));
    expect(mocks.client!.changeFirstRun.mock.calls[1][0].skippedSteps).toEqual([3]);
    fireEvent.click(screen.getByRole("button", { name: "Đóng hướng dẫn" }));
    await screen.findByRole("heading", { name: "Hướng dẫn lần đầu" });
    expect(mocks.client!.changeFirstRun.mock.calls[2][0].closed).toBe(true);
  });

  it("keeps an unknown write retryable with the same key and disables writes when offline or not owner", async () => {
    mocks.client!.changeFirstRun.mockRejectedValueOnce(new Error("response_lost"));
    render(<FirstRunPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Dùng thử" }));
    const checkbox = screen.getByRole("checkbox", { name: /Tôi đã cất/ });
    fireEvent.click(checkbox);
    await screen.findByText(/Chưa rõ kết quả/);
    fireEvent.click(screen.getByRole("button", { name: /Thử lại cùng khóa/ }));
    await waitFor(() => expect(mocks.client!.changeFirstRun).toHaveBeenCalledTimes(2));
    expect(mocks.client!.changeFirstRun.mock.calls[0][0].idempotencyKey).toBe(
      mocks.client!.changeFirstRun.mock.calls[1][0].idempotencyKey,
    );
    mocks.writable = false;
  });

  it("disables writes with an explanation when the session is not writable or is offline", async () => {
    mocks.writable = false;
    const first = render(<FirstRunPage />);
    expect(await screen.findByRole("button", { name: "Dùng thử" })).toBeDisabled();
    expect(screen.getByText("Chỉ chủ sở hữu có thể thay đổi hướng dẫn này.")).toBeInTheDocument();
    first.unmount();
    mocks.writable = true;
    const descriptor = Object.getOwnPropertyDescriptor(window.navigator, "onLine");
    Object.defineProperty(window.navigator, "onLine", { configurable: true, value: false });
    try {
      render(<FirstRunPage />);
      expect(await screen.findByRole("button", { name: "Dùng thử" })).toBeDisabled();
      expect(screen.getByText("Mất kết nối. Kết nối lại để thay đổi.")).toBeInTheDocument();
    } finally {
      Object.defineProperty(window.navigator, "onLine", descriptor ?? { configurable: true, value: true });
    }
  });

  it.each([
    "invalid_request",
    "invalid_idempotency_key",
    "idempotency_conflict",
    "stale_revision",
    "precondition_required",
    "offline",
  ])("shows the API error %s", async (code) => {
    mocks.client!.changeFirstRun.mockRejectedValueOnce(new Error(code));
    render(<FirstRunPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Dùng thử" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      firstRunErrorMessages[code as keyof typeof firstRunErrorMessages],
    );
  });

  it("links existing setup pages instead of rebuilding their forms", async () => {
    mocks.client!.firstRun.mockResolvedValue(
      view({
        mode: "real",
        recoveryConfirmed: true,
        recoveryReminder: false,
        steps: view().steps.map((step, index) => ({ ...step, state: index === 2 ? "current" : "waiting" })),
      }),
    );
    render(<FirstRunPage />);
    await screen.findByRole("heading", { name: "Chọn cách chạy" });
    expect(screen.queryByRole("link", { name: "Mở cài đặt" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("checkbox", { name: /Tôi hiểu agent/ }));
    expect(screen.getByRole("link", { name: "Mở cài đặt" })).toHaveAttribute("href", "/admin/settings");
    fireEvent.click(screen.getByRole("button", { name: /CLI viết mã/ }));
    expect(screen.getByRole("link", { name: "Mở CLI và tài khoản" })).toHaveAttribute(
      "href",
      "/workspace/runtime",
    );
    fireEvent.click(screen.getByRole("button", { name: /Project GitHub/ }));
    expect(screen.getByRole("link", { name: "Mở project có sẵn" })).toHaveAttribute(
      "href",
      "/workspace/repositories",
    );
    expect(screen.getByRole("link", { name: "Tạo project mẫu" })).toHaveAttribute("href", "/projects/new");
  });
});
