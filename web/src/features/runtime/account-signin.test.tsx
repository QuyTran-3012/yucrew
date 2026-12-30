import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { accountsFixture } from "@/lib/fixture/accounts";
import type { AccountsClient, SigninView } from "@/lib/accounts";
import { AccountSignin, defaultMethod } from "./account-signin";

const env = vi.hoisted(() => ({ client: null as AccountsClient | null, locale: "en", status: "ready" }));
vi.mock("@/lib/studio-provider", () => ({ useStudio: () => env }));
vi.mock("@/lib/i18n/provider", () => ({
  useLocale: () => ({ locale: env.locale }),
  useT: () => (key: string) => key,
}));
const tick = async () => {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(2000);
  });
};
const view = (overrides: Partial<SigninView> = {}): SigninView => ({
  id: "session",
  cli: "claude",
  method: "device",
  label: "Personal",
  accountId: null,
  state: "waiting",
  resultCode: "paste_code",
  link: "https://claude.ai/",
  deviceCode: null,
  codeRequested: true,
  revision: 1,
  etag: '"one"',
  createdAt: "2026-01-01T00:00:00Z",
  expiresAt: "2030-01-01T00:00:00Z",
  ...overrides,
});
const show = (cli: "claude" | "codex" = "claude", resume?: SigninView) =>
  render(<AccountSignin cli={cli} accounts={[]} resume={resume} onClose={() => {}} onDone={() => {}} />);
const start = async () => {
  fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Personal" } });
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Start sign-in" }));
  });
};
beforeEach(() => {
  localStorage.clear();
  vi.useFakeTimers();
  env.client = accountsFixture({ storage: localStorage, online: () => true });
  env.locale = "en";
  env.status = "ready";
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
});
describe("AccountSignin", () => {
  it("chooses browser only on localhost", () => {
    expect(defaultMethod("codex", "localhost")).toBe("browser");
    expect(defaultMethod("claude", "a.localhost")).toBe("browser");
    expect(defaultMethod("codex", "example.test")).toBe("device");
    expect(defaultMethod("claude", "example.test")).toBe("paste");
    show("codex");
    expect(screen.getByRole("radio", { name: /Device code/ })).toBeInTheDocument();
    expect(screen.getByRole("radio", { name: /Browser on this machine/ })).toBeChecked();
  });
  it("shows no code for a browser session and offers browser after device failure", () => {
    show(
      "codex",
      view({
        cli: "codex",
        method: "browser",
        codeRequested: false,
        link: "https://auth.openai.com/oauth/authorize",
      }),
    );
    expect(screen.queryByLabelText("Code from the Claude page")).not.toBeInTheDocument();
    cleanup();
    show("codex", view({ cli: "codex", method: "device", state: "failed" }));
    expect(screen.getByRole("button", { name: "Try browser" })).toBeInTheDocument();
  });
  it("hides Claude paste when disabled and does not show a browser code box", () => {
    render(
      <AccountSignin
        cli="claude"
        accounts={[]}
        claudePasteEnabled={false}
        onClose={() => {}}
        onDone={() => {}}
      />,
    );
    expect(screen.queryByRole("radio", { name: /Paste code/ })).not.toBeInTheDocument();
    cleanup();
    show(
      "claude",
      view({
        method: "browser",
        codeRequested: false,
        link: "https://claude.com/cai/oauth/authorize?redirect_uri=http%3A%2F%2Flocalhost%3A1234%2Fcallback",
      }),
    );
    expect(screen.getByRole("link", { name: "Open" })).toBeInTheDocument();
    expect(screen.queryByLabelText("Code from the Claude page")).not.toBeInTheDocument();
  });
  it.each([
    [
      "browser",
      "https://claude.com/cai/oauth/authorize?redirect_uri=http%3A%2F%2Fevil.test%3A1234%2Fcallback",
    ],
    [
      "paste",
      "https://claude.ai/oauth/other?redirect_uri=https%3A%2F%2Fplatform.claude.com%2Foauth%2Fcode%2Fcallback",
    ],
  ] as const)("hides a Claude %s link with an invalid destination", (method, link) => {
    show("claude", view({ method, link }));
    expect(screen.queryByRole("link", { name: "Open" })).not.toBeInTheDocument();
  });
  it("walks through Claude, rejects a code and keeps it out of storage and console", async () => {
    const spy = vi.spyOn(console, "log");
    show();
    fireEvent.click(screen.getByRole("radio", { name: /Paste code/ }));
    await start();
    expect(screen.getByRole("heading", { name: "Starting the sign-in…" })).toHaveFocus();
    await tick();
    expect(screen.getByRole("heading", { name: "Waiting for sign-in" })).toHaveFocus();
    fireEvent.change(screen.getByLabelText("Code from the Claude page"), { target: { value: "wrong" } });
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Submit code" }));
    });
    expect(
      screen.getByText("Claude did not accept this code. Copy it again from the page."),
    ).toBeInTheDocument();
    const marker = ["marker", "sensitive", "value"].join("-");
    fireEvent.change(screen.getByLabelText("Code from the Claude page"), { target: { value: marker } });
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Submit code" }));
    });
    expect(JSON.stringify(localStorage).includes(marker)).toBe(false);
    expect(JSON.stringify(spy.mock.calls).includes(marker)).toBe(false);
    await tick();
    expect(screen.getByRole("heading", { name: "Signed in" })).toHaveFocus();
  });
  it("walks through ChatGPT and shows its device code", async () => {
    show("codex");
    fireEvent.click(screen.getByRole("radio", { name: /Device code/ }));
    await start();
    await tick();
    expect(screen.getByText("Enter this one-time code on that page")).toBeInTheDocument();
    await tick();
    await tick();
    expect(screen.getByRole("heading", { name: "Signed in" })).toBeInTheDocument();
  });
  it("resumes, hides foreign links, and cancels", async () => {
    const cancel = vi
      .spyOn(env.client!, "cancelSignin")
      .mockResolvedValue({ kind: "recorded", value: view({ state: "cancelled", resultCode: "cancelled" }) });
    show("claude", view({ link: "https://example.org/" }));
    expect(screen.queryByRole("link", { name: "Open" })).not.toBeInTheDocument();
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Cancel sign-in" }));
    });
    expect(cancel).toHaveBeenCalledOnce();
    expect(screen.getByRole("heading", { name: "Sign-in cancelled" })).toHaveFocus();
  });
  it.each(["expired", "failed"] as const)("shows %s and allows starting again", (state) => {
    show("claude", view({ state }));
    fireEvent.click(screen.getByRole("button", { name: "Start again" }));
    expect(screen.getByLabelText("Name")).toBeInTheDocument();
  });
  it("renders Vietnamese state and live announcement", () => {
    env.locale = "vi";
    show("claude", view());
    expect(screen.getByRole("heading", { name: "Đang chờ đăng nhập" })).toHaveFocus();
    expect(document.querySelector('[aria-live="polite"]')).toHaveTextContent("Đang chờ đăng nhập");
  });
  it("retries a lost start with the same key", async () => {
    const original = env.client!.startSignin;
    const keys: string[] = [];
    vi.spyOn(env.client!, "startSignin").mockImplementation(async (input, key) => {
      keys.push(key);
      const result = await original(input, key);
      if (keys.length === 1) throw new Error();
      return result;
    });
    show();
    await start();
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    });
    expect(keys).toHaveLength(2);
    expect(keys[0]).toBe(keys[1]);
    expect(screen.getByRole("heading", { name: "Starting the sign-in…" })).toBeInTheDocument();
  });
  it("requires acknowledgement for another subscription", async () => {
    const existing = (await env.client!.accounts()).clis.find((group) => group.cli === "claude")!.accounts;
    render(<AccountSignin cli="claude" accounts={existing} onClose={() => {}} onDone={() => {}} />);
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "New account" } });
    const button = screen.getByRole("button", { name: "Start sign-in" });
    expect(button).toBeDisabled();
    fireEvent.click(screen.getByRole("checkbox"));
    expect(button).toBeEnabled();
  });
  it("keeps retrying failed reads", async () => {
    const read = vi
      .spyOn(env.client!, "signin")
      .mockRejectedValueOnce(new Error())
      .mockResolvedValue(view({ state: "failed", resultCode: "worker_lost" }));
    show("claude", view());
    await tick();
    expect(screen.getByText("Could not read the session. Trying again…")).toBeInTheDocument();
    await tick();
    expect(read).toHaveBeenCalledTimes(2);
    expect(screen.getByRole("heading", { name: "Sign-in failed" })).toBeInTheDocument();
  });
  it("turns the writing buttons off while offline and does not overlap reads", async () => {
    let answer: (value: SigninView) => void = () => {};
    const read = vi
      .spyOn(env.client!, "signin")
      .mockImplementation(() => new Promise((resolve) => (answer = resolve)));
    env.status = "offline";
    show("claude", view());
    expect(screen.getByRole("button", { name: "Cancel sign-in" })).toBeDisabled();
    await tick();
    await tick();
    await tick();
    expect(read).toHaveBeenCalledOnce();
    await act(async () => answer(view({ state: "checking", codeRequested: false })));
    expect(screen.getByRole("heading", { name: "Checking the account…" })).toBeInTheDocument();
  });
});
