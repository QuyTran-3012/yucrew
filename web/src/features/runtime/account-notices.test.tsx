import { render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { accountsFixture } from "@/lib/fixture/accounts";
import type { RuntimeView } from "@/lib/studio-client";
import { AccountNotices } from "./account-notices";
const env = vi.hoisted(() => ({ locale: "en", worker: "ok" }));
vi.mock("@/lib/i18n/provider", () => ({ useLocale: () => ({ locale: env.locale }) }));
vi.mock("@/lib/studio-provider", () => ({
  useStudio: () => ({
    client: { serviceHealth: async () => ({ worker: env.worker, lastSeenAt: null, servicePaused: false }) },
  }),
}));
const runtime: RuntimeView = {
  accounts: [],
  profiles: [],
  quota: [],
  roles: [],
  rolesProblem: null,
  routes: [],
  running: [],
  runningTotal: 0,
  slots: { inUse: null, limit: 3 },
};
beforeEach(() => {
  localStorage.clear();
  env.locale = "en";
  env.worker = "ok";
});
const data = () => accountsFixture({ storage: localStorage, online: () => true }).accounts();
it.each([
  ["en", "No accounts yet"],
  ["vi", "Chưa có tài khoản"],
])("shows empty in %s", (lang, title) => {
  env.locale = lang;
  render(
    <AccountNotices accounts={{ boxReady: true, claudePasteEnabled: true, clis: [] }} runtime={runtime} />,
  );
  expect(screen.getByText(title)).toBeInTheDocument();
});
it("shows no worker alone", async () => {
  env.worker = "lost";
  render(<AccountNotices accounts={await data()} runtime={runtime} />);
  expect(await screen.findByText("No worker is running")).toBeInTheDocument();
  expect(screen.queryByText("No accounts yet")).not.toBeInTheDocument();
});
it("shows one CLI exhausted and its next try", async () => {
  const a = await data();
  a.clis[0].accounts.forEach((x) => {
    x.state = "quota";
    x.nextTryAt = "2030-01-01T00:00:00Z";
  });
  render(<AccountNotices accounts={a} runtime={runtime} />);
  expect(screen.getByText("Every Claude account is out of quota")).toBeInTheDocument();
  expect(screen.getByText(/Next try:/)).toBeInTheDocument();
  expect(screen.queryByText("No account has quota left")).not.toBeInTheDocument();
});
it("shows all exhausted", async () => {
  const a = await data();
  a.clis
    .flatMap((c) => c.accounts)
    .forEach((x) => {
      x.state = "quota";
    });
  render(<AccountNotices accounts={a} runtime={runtime} />);
  expect(screen.getByText("No account has quota left")).toBeInTheDocument();
  expect(screen.queryByText("Every Claude account is out of quota")).not.toBeInTheDocument();
});
it("shows missing strong model", async () => {
  const roles: RuntimeView["roles"] = [
    {
      role: "Planner",
      order: ["claude", "codex"],
      level: "strong",
      choices: [
        {
          tier: "strong",
          cli: null,
          account: null,
          model: null,
          nextTryAt: null,
          reason: "model_not_allowed",
          skipped: [],
        },
      ],
    },
  ];
  render(<AccountNotices accounts={await data()} runtime={{ ...runtime, roles }} />);
  expect(screen.getByText("No account may use the strong model")).toBeInTheDocument();
});
it("shows no notice when all is well", async () => {
  render(<AccountNotices accounts={await data()} runtime={runtime} />);
  await waitFor(() => expect(screen.queryByRole("status")).not.toBeInTheDocument());
});
it("shows Vietnamese worker, quota and model notices from their data", async () => {
  env.locale = "vi";
  env.worker = "lost";
  const a = await data();
  a.clis[0].accounts.forEach((x) => {
    x.state = "quota";
  });
  const roles: RuntimeView["roles"] = [
    {
      role: "Planner",
      order: ["claude", "codex"],
      level: "strong",
      choices: [
        {
          tier: "strong",
          cli: null,
          account: null,
          model: null,
          nextTryAt: null,
          reason: "model_not_allowed",
          skipped: [],
        },
      ],
    },
  ];
  const view = render(<AccountNotices accounts={a} runtime={{ ...runtime, roles }} />);
  expect(await screen.findByText("Không có worker đang chạy")).toBeInTheDocument();
  expect(screen.getByText("Mọi tài khoản Claude đều hết quota")).toBeInTheDocument();
  expect(screen.getByText("Không tài khoản nào dùng được model mạnh")).toBeInTheDocument();
  a.clis[1].accounts.forEach((x) => {
    x.state = "quota";
  });
  view.rerender(<AccountNotices accounts={a} runtime={{ ...runtime, roles: [] }} />);
  expect(screen.getByText("Không tài khoản nào còn quota")).toBeInTheDocument();
});
