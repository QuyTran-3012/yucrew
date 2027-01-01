import { expect, it, vi } from "vitest";
import { createApiClient } from "./api-client";
import { createHarness } from "../fixture/test-harness";

it("shares system data and handles older servers", async () => {
  const fixture = createHarness().client;
  const view = await fixture.system();
  expect(view.kind).toBe("done");
  const fetcher = vi.fn<typeof fetch>().mockResolvedValue(new Response(null, { status: 404 }));
  const api = createApiClient({
    origin: "http://localhost",
    fetch: fetcher,
    online: () => true,
    eventSource: () => {
      throw Error();
    },
  });
  expect(await api.system()).toEqual({ kind: "not_supported" });
});

it("sends command preconditions and idempotency key", async () => {
  const { systemApi } = await import("./system-client");
  const request = vi.fn(async () => Response.json({ commandId: "command" }));
  const client = systemApi({ request, token: async () => "csrf" });
  await client.systemAction("worker", "restart", "wait", '"revision"', "key");
  expect(request).toHaveBeenCalledWith("/api/v1/system/services/worker/restart", {
    method: "POST",
    headers: {
      "Idempotency-Key": "key",
      "X-CSRF-Token": "csrf",
      "Content-Type": "application/json",
      "If-Match": '"revision"',
    },
    body: JSON.stringify({ mode: "wait" }),
  });
});

it("sends backup commands with the current revision and stable idempotency key", async () => {
  const { systemApi } = await import("./system-client");
  const request = vi.fn(async () => Response.json({ commandId: "backup-command" }));
  const client = systemApi({ request, token: async () => "csrf" });
  await client.systemBackup('"revision"', "backup-key");
  await client.systemBackupCheck('"revision"', "check-key");
  expect(request).toHaveBeenNthCalledWith(1, "/api/v1/system/backups", {
    method: "POST",
    headers: {
      "Idempotency-Key": "backup-key",
      "X-CSRF-Token": "csrf",
      "If-Match": '"revision"',
    },
  });
  expect(request).toHaveBeenNthCalledWith(2, "/api/v1/system/backups/check", {
    method: "POST",
    headers: {
      "Idempotency-Key": "check-key",
      "X-CSRF-Token": "csrf",
      "If-Match": '"revision"',
    },
  });
});

it("sends all restore confirmations with the current revision and key", async () => {
  const { systemApi } = await import("./system-client");
  const request = vi.fn(async () => Response.json({ resumed: true }));
  const client = systemApi({ request, token: async () => "csrf" });
  await client.systemResume('"revision"', "resume-key", {
    dataChecked: true,
    githubChecked: true,
    accountsChecked: true,
  });
  expect(request).toHaveBeenCalledWith("/api/v1/system/resume", {
    method: "POST",
    headers: {
      "Idempotency-Key": "resume-key",
      "X-CSRF-Token": "csrf",
      "Content-Type": "application/json",
      "If-Match": '"revision"',
    },
    body: JSON.stringify({ dataChecked: true, githubChecked: true, accountsChecked: true }),
  });
});

it("preserves server errors from system reads", async () => {
  const { systemApi } = await import("./system-client");
  const request = vi.fn(async () => Response.json({ code: "manager_offline" }, { status: 503 }));
  const client = systemApi({ request, token: async () => "csrf" });
  await expect(client.systemLogs("worker", 200)).rejects.toThrow("manager_offline");
});
