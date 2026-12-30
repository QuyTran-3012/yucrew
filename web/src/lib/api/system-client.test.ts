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

it("preserves server errors from system reads", async () => {
  const { systemApi } = await import("./system-client");
  const request = vi.fn(async () => Response.json({ code: "manager_offline" }, { status: 503 }));
  const client = systemApi({ request, token: async () => "csrf" });
  await expect(client.systemLogs("worker", 200)).rejects.toThrow("manager_offline");
});
