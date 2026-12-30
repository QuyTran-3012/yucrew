import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import type { SigninView } from "@/lib/accounts";
import { AccountAdd } from "./account-add";
const env = vi.hoisted(() => ({ locale: "en", session: null as SigninView | null }));
vi.mock("@/lib/i18n/provider", () => ({ useLocale: () => ({ locale: env.locale }) }));
vi.mock("@/lib/studio-provider", () => ({
  useStudio: () => ({ client: { currentSignin: async () => env.session } }),
}));
vi.mock("./account-signin", () => ({
  AccountSignin: ({ cli, resume }: { cli: string; resume?: SigninView }) => (
    <p>
      signin {cli} {resume?.label}
    </p>
  ),
}));
vi.mock("./account-form", () => ({
  AccountForm: ({ cli, mode }: { cli: string; mode: string }) => (
    <p>
      {cli} {mode}
    </p>
  ),
}));
beforeEach(() => {
  env.locale = "en";
  env.session = null;
});
it.each([
  ["^Codex", "signin codex"],
  ["^Claude", "signin claude"],
  ["^API key", "claude api_key"],
])("opens %s", async (label, result) => {
  render(<AccountAdd accounts={[]} onClose={() => {}} onDone={() => {}} />);
  await waitFor(() => expect(screen.getByRole("button", { name: new RegExp(label) })).toBeEnabled());
  fireEvent.click(screen.getByRole("button", { name: new RegExp(label) }));
  expect(screen.getByText(result)).toBeInTheDocument();
});
it("focuses the heading and resumes an open session", async () => {
  env.session = {
    id: "session",
    cli: "codex",
    method: "device",
    label: "Work",
    accountId: null,
    state: "waiting",
    resultCode: null,
    link: null,
    deviceCode: null,
    codeRequested: false,
    revision: 1,
    etag: "tag",
    createdAt: "2026-01-01T00:00:00Z",
    expiresAt: "2030-01-01T00:00:00Z",
  };
  render(<AccountAdd accounts={[]} onClose={() => {}} onDone={() => {}} />);
  expect(screen.getByRole("heading", { name: "Add account" })).toHaveFocus();
  fireEvent.click(await screen.findByRole("button", { name: "Return to the current sign-in" }));
  expect(screen.getByText("signin codex Work")).toBeInTheDocument();
});
it("shows Vietnamese choices", async () => {
  env.locale = "vi";
  render(<AccountAdd accounts={[]} onClose={() => {}} onDone={() => {}} />);
  expect(screen.getByRole("heading", { name: "Thêm tài khoản" })).toHaveFocus();
  expect(await screen.findByRole("button", { name: /Đăng nhập bằng gói ChatGPT/ })).toBeInTheDocument();
});
it.each([
  ["^Codex", "signin codex"],
  ["^Claude", "signin claude"],
  ["^API key", "claude api_key"],
])("opens Vietnamese choice %s", async (label, result) => {
  env.locale = "vi";
  render(<AccountAdd accounts={[]} onClose={() => {}} onDone={() => {}} />);
  await waitFor(() => expect(screen.getByRole("button", { name: new RegExp(label) })).toBeEnabled());
  fireEvent.click(screen.getByRole("button", { name: new RegExp(label) }));
  expect(screen.getByText(result)).toBeInTheDocument();
});

it.each(["en", "vi"])("removes the legacy Claude token choice in %s", async (locale) => {
  env.locale = locale;
  render(<AccountAdd accounts={[]} onClose={() => {}} onDone={() => {}} />);
  await waitFor(() => expect(screen.queryByRole("status")).not.toBeInTheDocument());
  expect(
    screen.queryByRole("button", { name: /Paste an existing Claude token|Dán token Claude có sẵn/ }),
  ).not.toBeInTheDocument();
});
