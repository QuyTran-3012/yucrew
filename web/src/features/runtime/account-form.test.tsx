import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { accountsFixture } from "@/lib/fixture/accounts";
import type { AccountsClient } from "@/lib/accounts";
import { AccountForm } from "./account-form";

const env = vi.hoisted(() => ({ client: null as AccountsClient | null, locale: "en", status: "ready" }));
vi.mock("@/lib/studio-provider", () => ({ useStudio: () => env }));
vi.mock("@/lib/i18n/provider", () => ({
  useLocale: () => ({ locale: env.locale }),
  useT: () => (s: string) => s,
}));
const tick = async () => {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(2000);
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
it("checks and saves with the checked revision while keeping the key out of storage", async () => {
  const done = vi.fn();
  const marker = ["sample", "secret", "marker"].join("-");
  render(<AccountForm cli="claude" mode="api_key" accounts={[]} onClose={() => {}} onDone={done} />);
  fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Personal" } });
  fireEvent.change(screen.getByLabelText("API key"), { target: { value: marker } });
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Check" }));
  });
  await tick();
  await tick();
  expect(screen.getByRole("button", { name: "Save account" })).toBeEnabled();
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Save account" }));
  });
  await tick();
  expect(done).toHaveBeenCalledOnce();
  expect(JSON.stringify(localStorage).includes(marker)).toBe(false);
});

async function fill() {
  fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Personal" } });
  fireEvent.change(screen.getByLabelText("API key"), { target: { value: "example" } });
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Check" }));
  });
  await tick();
  await tick();
}
it.each(["Name", "API key", "Models to turn on", "How the key is sent", "Provider"])(
  "disables save and cancels after editing %s",
  async (field) => {
    const cancel = vi.spyOn(env.client!, "cancelAccountDraft");
    render(<AccountForm cli="claude" mode="api_key" accounts={[]} onClose={() => {}} onDone={() => {}} />);
    await fill();
    expect(screen.getByRole("button", { name: "Save account" })).toBeEnabled();
    await act(async () => {
      fireEvent.change(screen.getByLabelText(field), {
        target: {
          value:
            field === "Provider" ? "claude:custom" : field === "How the key is sent" ? "bearer" : "changed",
        },
      });
    });
    expect(screen.getByRole("button", { name: "Save account" })).toBeDisabled();
    expect(cancel).toHaveBeenCalledOnce();
  },
);
it("rejects invalid URLs, splits a valid custom URL, and clears the key on address change", async () => {
  const create = vi.spyOn(env.client!, "createAccountDraft");
  render(<AccountForm cli="claude" mode="api_key" accounts={[]} onClose={() => {}} onDone={() => {}} />);
  fireEvent.change(screen.getByLabelText("Provider"), { target: { value: "claude:custom" } });
  const url = screen.getByLabelText(/Base URL/);
  fireEvent.change(url, { target: { value: "http://example.org/v1" } });
  await fill();
  expect(create).not.toHaveBeenCalled();
  fireEvent.change(url, { target: { value: "not a url" } });
  expect(screen.getByRole("button", { name: "Check" })).toBeDisabled();
  fireEvent.change(url, { target: { value: "https://example.org/v1" } });
  expect(screen.getByLabelText("API key")).toHaveValue("");
  fireEvent.change(screen.getByLabelText("API key"), { target: { value: "example" } });
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Check" }));
  });
  expect(create.mock.calls[0][0]).toMatchObject({
    customOrigin: "https://example.org",
    apiPath: "/v1",
    authStyle: "bearer",
  });
});
it("retries a lost response with the same idempotency key", async () => {
  const original = env.client!.createAccountDraft.bind(env.client);
  const spy = vi.spyOn(env.client!, "createAccountDraft").mockImplementationOnce(async (body, key) => {
    await original(body, key);
    throw new Error("lost");
  });
  render(<AccountForm cli="claude" mode="api_key" accounts={[]} onClose={() => {}} onDone={() => {}} />);
  await fill();
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  });
  expect(spy.mock.calls[0][1]).toBe(spy.mock.calls[1][1]);
  await tick();
  await tick();
  expect(screen.getByRole("button", { name: "Save account" })).toBeEnabled();
});
it("closes and cancels an unsaved draft", async () => {
  const cancel = vi.spyOn(env.client!, "cancelAccountDraft");
  const close = vi.fn();
  render(<AccountForm cli="claude" mode="api_key" accounts={[]} onClose={close} onDone={() => {}} />);
  await fill();
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  });
  expect(close).toHaveBeenCalledOnce();
  expect(cancel).toHaveBeenCalledOnce();
  expect(screen.getByLabelText("API key")).toHaveValue("");
});
it("accepts another API key without subscription terms and displays Vietnamese", async () => {
  env.locale = "vi";
  const accounts = (await env.client!.accounts()).clis[0].accounts;
  render(
    <AccountForm cli="claude" mode="api_key" accounts={accounts} onClose={() => {}} onDone={() => {}} />,
  );
  expect(screen.getByRole("heading", { name: "Thêm API key" })).toHaveFocus();
  fireEvent.change(screen.getByLabelText("Tên"), { target: { value: "Khác" } });
  fireEvent.change(screen.getByLabelText("API key"), { target: { value: "example" } });
  expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Kiểm tra" })).toBeEnabled();
});
it.each([
  ["Bad key", "The provider rejected the key"],
  ["No model", "The selected model"],
  ["Out of quota", "no quota"],
])("shows failure for %s", async (label, message) => {
  render(<AccountForm cli="claude" mode="api_key" accounts={[]} onClose={() => {}} onDone={() => {}} />);
  await fill();
  fireEvent.change(screen.getByLabelText("Name"), { target: { value: label } });
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Check" }));
  });
  await tick();
  await tick();
  expect(screen.getByText(new RegExp(message))).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Save account" })).toBeDisabled();
});
it("prefills a replacement and sends its account id", async () => {
  const account = (await env.client!.accounts()).clis[0].accounts[0];
  const create = vi.spyOn(env.client!, "createAccountDraft");
  render(
    <AccountForm
      cli="claude"
      mode="api_key"
      account={account}
      accounts={[account]}
      onClose={() => {}}
      onDone={() => {}}
    />,
  );
  expect(screen.getByLabelText("Name")).toHaveValue(account.label);
  expect(screen.getByLabelText("Name")).toHaveAttribute("readonly");
  fireEvent.change(screen.getByLabelText("API key"), { target: { value: "example" } });
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Check" }));
  });
  expect(create.mock.calls[0][0].accountId).toBe(account.id);
  expect(create.mock.calls[0][0].models).toEqual([]);
  expect(screen.queryByLabelText("Models to turn on")).not.toBeInTheDocument();
});
it("cancels a draft created after the form closes", async () => {
  const client = env.client!;
  const original = client.createAccountDraft.bind(client);
  let release!: () => void;
  const barrier = new Promise<void>((resolve) => {
    release = resolve;
  });
  vi.spyOn(client, "createAccountDraft").mockImplementation(async (body, key) => {
    const result = await original(body, key);
    await barrier;
    return result;
  });
  const cancel = vi.spyOn(client, "cancelAccountDraft");
  const ui = render(
    <AccountForm cli="claude" mode="api_key" accounts={[]} onClose={() => ui.unmount()} onDone={() => {}} />,
  );
  fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Personal" } });
  fireEvent.change(screen.getByLabelText("API key"), { target: { value: "example" } });
  fireEvent.click(screen.getByRole("button", { name: "Check" }));
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    release();
  });
  expect(cancel).toHaveBeenCalledOnce();
});
it.each([
  "address",
  "key",
  "money",
  "quota",
  "model_missing",
  "protocol",
  "timeout",
  "cli_required",
  "cli_unavailable",
  "box_reset",
  "worker_lost",
])("does not enable Save for check result %s", async (code) => {
  const original = env.client!.accountDraft.bind(env.client);
  vi.spyOn(env.client!, "accountDraft").mockImplementation(async (id) => {
    const value = await original(id);
    return value.state === "checked"
      ? { ...value, state: "failed", resultCode: code, result: { lines: [code], models: [] } }
      : value;
  });
  render(<AccountForm cli="claude" mode="api_key" accounts={[]} onClose={() => {}} onDone={() => {}} />);
  await fill();
  expect(screen.getByRole("button", { name: "Save account" })).toBeDisabled();
  expect(screen.getAllByText(/Failed/).length).toBeGreaterThan(0);
});
it("shows model list absence as a successful check", async () => {
  const original = env.client!.accountDraft.bind(env.client);
  vi.spyOn(env.client!, "accountDraft").mockImplementation(async (id) => {
    const value = await original(id);
    return value.state === "checked"
      ? { ...value, result: { lines: ["address", "none", "models", "ok"], models: [] } }
      : value;
  });
  render(<AccountForm cli="claude" mode="api_key" accounts={[]} onClose={() => {}} onDone={() => {}} />);
  await fill();
  expect(screen.getByText(/model list: not available/)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Save account" })).toBeEnabled();
});
it("locks edits while a save request is in flight", async () => {
  let release!: () => void;
  const barrier = new Promise<void>((resolve) => {
    release = resolve;
  });
  const original = env.client!.saveAccountDraft.bind(env.client);
  vi.spyOn(env.client!, "saveAccountDraft").mockImplementation(async (body, key) => {
    await barrier;
    return original(body, key);
  });
  render(<AccountForm cli="claude" mode="api_key" accounts={[]} onClose={() => {}} onDone={() => {}} />);
  await fill();
  fireEvent.click(screen.getByRole("button", { name: "Save account" }));
  expect(screen.getByLabelText("Name")).toBeDisabled();
  await act(async () => {
    release();
  });
});
it("says which model failed and leaves the key nowhere after closing", async () => {
  const marker = ["sample", "secret", "marker"].join("-");
  const spies = (["log", "info", "warn", "error", "debug"] as const).map((name) => vi.spyOn(console, name));
  const original = env.client!.accountDraft.bind(env.client);
  vi.spyOn(env.client!, "accountDraft").mockImplementation(async (id) => {
    const value = await original(id);
    const model = (name: string, status: string) => ({ model: name, status, source: null, checkedAt: null });
    return value.state === "checked"
      ? {
          ...value,
          state: "failed",
          resultCode: "model_missing",
          result: {
            lines: ["address", "key", "model_missing"],
            models: [model("light", "available"), model("hard", "not_allowed")],
          },
        }
      : value;
  });
  const ui = render(
    <AccountForm cli="claude" mode="api_key" accounts={[]} onClose={() => ui.unmount()} onDone={() => {}} />,
  );
  await fill();
  fireEvent.change(screen.getByLabelText("API key"), { target: { value: marker } });
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Check" }));
  });
  await tick();
  await tick();
  expect(screen.getByText(/light: Answered and turned on/)).toBeInTheDocument();
  expect(screen.getByText(/hard: Did not answer/)).toBeInTheDocument();
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  });
  expect(document.documentElement.outerHTML.includes(marker)).toBe(false);
  expect(JSON.stringify(localStorage).includes(marker)).toBe(false);
  expect(JSON.stringify(spies.map((spy) => spy.mock.calls)).includes(marker)).toBe(false);
});

it("switches the source, clears what belongs to the other one and sends the new provider", async () => {
  render(<AccountForm cli="claude" mode="api_key" accounts={[]} onClose={() => {}} onDone={() => {}} />);
  await fill();
  const create = vi.spyOn(env.client!, "createAccountDraft");
  fireEvent.change(screen.getByLabelText("Provider"), { target: { value: "codex:default" } });
  expect(screen.getByLabelText("API key")).toHaveValue("");
  expect(screen.getByLabelText("Models to turn on")).toHaveValue("");
  expect(screen.queryByLabelText("How the key is sent")).toBeNull();
  await fill();
  expect(create).toHaveBeenCalledWith(expect.objectContaining({ provider: "openai" }), expect.any(String));
  expect(create.mock.calls[0][0]).not.toHaveProperty("authStyle");
});

it("keeps the source of an account whose key is replaced", async () => {
  const account = (await env.client!.accounts()).clis[0].accounts[0];
  render(
    <AccountForm
      cli="claude"
      mode="api_key"
      account={account}
      accounts={[]}
      onClose={() => {}}
      onDone={() => {}}
    />,
  );
  const options = Array.from(screen.getByLabelText("Provider").querySelectorAll("option"));
  expect(options.map((option) => option.textContent)).toEqual([
    "Anthropic",
    "Custom address, Anthropic format",
  ]);
});

it("accepts automatic models and refuses more than five names", async () => {
  render(<AccountForm cli="claude" mode="api_key" accounts={[]} onClose={() => {}} onDone={() => {}} />);
  fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Personal" } });
  fireEvent.change(screen.getByLabelText("API key"), { target: { value: "example" } });
  expect(screen.getByRole("button", { name: "Check" })).toBeEnabled();
  expect(screen.getByLabelText("Models to turn on")).toHaveAccessibleDescription(/empty/i);
  fireEvent.change(screen.getByLabelText("Models to turn on"), { target: { value: "a\nb\nc\nd\ne\nf" } });
  expect(screen.getByRole("button", { name: "Check" })).toBeDisabled();
  expect(screen.getByLabelText("Models to turn on")).toHaveAccessibleDescription(/five/i);
});

it.each([
  ["en", "Answered and turned on", "Did not answer"],
  ["vi", "Đã trả lời và được bật", "Không trả lời"],
] as const)("shows each model result in %s", async (locale, yes, no) => {
  env.locale = locale;
  render(<AccountForm cli="claude" mode="api_key" accounts={[]} onClose={() => {}} onDone={() => {}} />);
  fireEvent.change(screen.getByLabelText(locale === "en" ? "Name" : "Tên"), {
    target: { value: "Personal" },
  });
  fireEvent.change(screen.getByLabelText("API key"), { target: { value: "example" } });
  fireEvent.change(screen.getByLabelText(locale === "en" ? "Models to turn on" : "Model cần bật"), {
    target: { value: "one\nsample-not-allowed\nthree" },
  });
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: locale === "en" ? "Check" : "Kiểm tra" }));
  });
  await tick();
  await tick();
  expect(screen.getByText(`one: ${yes}`)).toBeInTheDocument();
  expect(screen.getByText(`sample-not-allowed: ${no}`)).toBeInTheDocument();
  expect(screen.getByText(`three: ${yes}`)).toBeInTheDocument();
});
