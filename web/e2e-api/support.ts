import { expect, request, test as base } from "@playwright/test";

export const test = base.extend<{ password: string }>({
  password: async ({}, runWithPassword) => {
    const port = process.env.E2E_API_PORT ?? "18100";
    const api = await request.newContext({ baseURL: `http://127.0.0.1:${port}` });
    try {
      const response = await api.post("/__test__/reset");
      expect(response.ok()).toBeTruthy();
      const data = (await response.json()) as { password: string };
      await runWithPassword(data.password);
    } finally {
      await api.dispose();
    }
  },
});
export async function notifyOff() {
  const port = process.env.E2E_API_PORT ?? "18100";
  const api = await request.newContext({ baseURL: `http://127.0.0.1:${port}` });
  try {
    const response = await api.post("/__test__/fault", { data: { kind: "notify_off" } });
    expect(response.ok()).toBeTruthy();
  } finally {
    await api.dispose();
  }
}
export { expect };

export async function accountsOn() {
  const port = process.env.E2E_API_PORT ?? "18100";
  const api = await request.newContext({ baseURL: `http://127.0.0.1:${port}` });
  try {
    expect((await api.post("/__test__/fault", { data: { kind: "accounts_on" } })).ok()).toBeTruthy();
  } finally {
    await api.dispose();
  }
}

export async function releaseReady() {
  const port = process.env.E2E_API_PORT ?? "18100";
  const api = await request.newContext({ baseURL: `http://127.0.0.1:${port}` });
  try {
    expect((await api.post("/__test__/fault", { data: { kind: "release_ready" } })).ok()).toBeTruthy();
  } finally {
    await api.dispose();
  }
}

export async function workerSilent() {
  const port = process.env.E2E_API_PORT ?? "18100";
  const api = await request.newContext({ baseURL: `http://127.0.0.1:${port}` });
  try {
    expect((await api.post("/__test__/fault", { data: { kind: "worker_silent" } })).ok()).toBeTruthy();
  } finally {
    await api.dispose();
  }
}

export async function budgetFault(
  kind: "request_budget" | "usage_unknown",
  requestId: string,
  tokenLimit?: number,
) {
  const port = process.env.E2E_API_PORT ?? "18100";
  const api = await request.newContext({ baseURL: `http://127.0.0.1:${port}` });
  try {
    expect((await api.post("/__test__/fault", { data: { kind, requestId, tokenLimit } })).ok()).toBeTruthy();
  } finally {
    await api.dispose();
  }
}

async function signalWorker(signal: NodeJS.Signals) {
  const { readFile } = await import("node:fs/promises");
  const { tmpdir } = await import("node:os");
  const { join } = await import("node:path");
  const port = process.env.E2E_API_PORT ?? "18100";
  const pid = Number(
    await readFile(join(process.env.TMPDIR ?? tmpdir(), `aegisflow-e2e-worker-${port}.pid`), "utf8"),
  );
  if (!Number.isSafeInteger(pid) || pid <= 1) throw new Error("Invalid worker process group");
  process.kill(-pid, signal);
}
export const stopWorker = () => signalWorker("SIGSTOP");
export const continueWorker = () => signalWorker("SIGCONT");

export async function quotaWait(requestId: string) {
  const port = process.env.E2E_API_PORT ?? "18100";
  const api = await request.newContext({ baseURL: `http://127.0.0.1:${port}` });
  try {
    expect(
      (await api.post("/__test__/fault", { data: { kind: "quota_wait", requestId } })).ok(),
    ).toBeTruthy();
  } finally {
    await api.dispose();
  }
}
