import { afterEach, describe, expect, it, vi } from "vitest";
import { createSessionClient } from "./session";

describe("session client", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it("retries the session GET once after a network TypeError", async () => {
    vi.useFakeTimers();
    const fetcher = vi
      .fn<typeof fetch>()
      .mockRejectedValueOnce(new TypeError("network"))
      .mockResolvedValueOnce(Response.json({ csrfToken: "csrf" }))
      .mockResolvedValueOnce(new Response(null, { status: 204 }));
    const client = createSessionClient({ origin: "https://example.test", fetch: fetcher });
    const pending = client.logout();
    await vi.advanceTimersByTimeAsync(300);
    await expect(pending).resolves.toBeUndefined();
    expect(fetcher).toHaveBeenCalledTimes(3);
    expect(fetcher.mock.calls[2][1]).toMatchObject({ method: "DELETE" });
  });

  it("maps login responses and sends credentials", async () => {
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(new Response("{}", { status: 200 }))
      .mockResolvedValueOnce(new Response(null, { status: 401 }))
      .mockResolvedValueOnce(new Response(null, { status: 429, headers: { "Retry-After": "12" } }))
      .mockResolvedValueOnce(new Response(null, { status: 429 }));
    const client = createSessionClient({ origin: "https://example.test", fetch: fetcher });
    expect(await client.login("word")).toEqual({ kind: "ok" });
    expect(fetcher.mock.calls[0][1]).toMatchObject({
      method: "POST",
      credentials: "same-origin",
      body: JSON.stringify({ password: "word" }),
    });
    expect(await client.login("word")).toEqual({ kind: "invalid" });
    expect(await client.login("word")).toEqual({ kind: "throttled", retryAfterSeconds: 12 });
    expect(await client.login("word")).toEqual({ kind: "throttled", retryAfterSeconds: 60 });
  });
  it("gets a CSRF token for logout and accepts an expired session", async () => {
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(Response.json({ csrfToken: "csrf" }))
      .mockResolvedValueOnce(new Response(null, { status: 204 }))
      .mockResolvedValueOnce(new Response(null, { status: 401 }));
    const client = createSessionClient({ origin: "https://example.test", fetch: fetcher });
    await client.logout();
    expect(fetcher.mock.calls[1][1]).toMatchObject({
      method: "DELETE",
      credentials: "same-origin",
      headers: { "X-CSRF-Token": "csrf" },
    });
    await expect(client.logout()).resolves.toBeUndefined();
  });
  it("reports lost responses without exposing the password", async () => {
    const fetcher = vi
      .fn<typeof fetch>()
      .mockRejectedValueOnce(new Error("network"))
      .mockResolvedValueOnce(new Response(null, { status: 503 }));
    const client = createSessionClient({ origin: "https://example.test", fetch: fetcher });
    await expect(client.login("word")).rejects.toThrow("response_lost");
    await expect(client.login("word")).rejects.toThrow("response_lost");
  });
});
