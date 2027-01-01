import type { SystemClient } from "../system";
import type { Transport } from "./agent-drafts-client";
const base = "/api/v1/system";
export function systemApi({ request, token }: Pick<Transport, "request" | "token">): SystemClient {
  async function read<T>(path: string): Promise<T> {
    const response = await request(path);
    if (!response.ok) {
      const value = await response.json().catch(() => ({}));
      throw new Error(typeof value.code === "string" ? value.code : "response_lost");
    }
    return response.json() as Promise<T>;
  }
  async function write<T = { commandId: string }>(
    path: string,
    key: string,
    body?: object,
    etag?: string,
  ): Promise<T> {
    const headers: Record<string, string> = { "Idempotency-Key": key, "X-CSRF-Token": await token() };
    if (body) headers["Content-Type"] = "application/json";
    if (etag) headers["If-Match"] = etag;
    const response = await request(path, {
      method: "POST",
      headers,
      ...(body ? { body: JSON.stringify(body) } : {}),
    });
    if (!response.ok) {
      const value = await response.json().catch(() => ({}));
      throw new Error(typeof value.code === "string" ? value.code : "response_lost");
    }
    return response.json() as Promise<T>;
  }
  return {
    async system() {
      const response = await request(base);
      if (response.status === 404) return { kind: "not_supported" };
      if (response.status === 403) return { kind: "not_allowed" };
      if (!response.ok) throw new Error("response_lost");
      return { kind: "done", value: await response.json() };
    },
    systemCheck: (key) => write(`${base}/check`, key),
    systemAction: (id, action, mode, etag, key) =>
      write(`${base}/services/${id}/${action}`, key, { mode }, etag),
    systemLogs: (id, lines) => read(`${base}/services/${id}/logs?lines=${lines}`),
    systemCleanup: () => read(`${base}/cleanup`),
    systemClean: (digest, ids, key) => write(`${base}/cleanup`, key, { digest, ids }),
    systemCommand: (id) => read(`${base}/commands/${encodeURIComponent(id)}`),
    systemBackup: (etag, key) => write(`${base}/backups`, key, undefined, etag),
    systemBackupCheck: (etag, key) => write(`${base}/backups/check`, key, undefined, etag),
    systemResume: (etag, key, body) => write(`${base}/resume`, key, body, etag),
  };
}
