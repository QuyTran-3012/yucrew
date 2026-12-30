import type { SkillAddClient } from "../skill-add";
import type { Transport } from "./agent-drafts-client";
const base = "/api/v1/skills";
export function skillAddApi({ request, token }: Pick<Transport, "request" | "token">): SkillAddClient {
  async function call<T>(path: string, body?: object, key?: string, etag?: string): Promise<T> {
    const headers: Record<string, string> = {};
    if (body !== undefined || key !== undefined) {
      headers["X-CSRF-Token"] = await token();
      if (body !== undefined) headers["Content-Type"] = "application/json";
      if (key !== undefined) headers["Idempotency-Key"] = key;
      if (etag !== undefined) headers["If-Match"] = etag;
    }
    const response = await request(
      path,
      body !== undefined || key !== undefined
        ? { method: "POST", headers, ...(body !== undefined ? { body: JSON.stringify(body) } : {}) }
        : undefined,
    );
    if (!response.ok) {
      const value = await response.json().catch(() => ({}));
      throw new Error(
        typeof value.code === "string"
          ? value.code
          : response.status === 412
            ? "stale_revision"
            : "response_lost",
      );
    }
    if (response.status === 202 || response.status === 204) return undefined as T;
    return response.json() as Promise<T>;
  }
  const path = (id: string) => `${base}/searches/${encodeURIComponent(id)}`;
  return {
    async skillSearches() {
      const response = await request(`${base}/searches?limit=10`);
      if (response.status === 404) return { kind: "not_supported" };
      if (response.status === 403) return { kind: "not_allowed" };
      if (!response.ok) throw new Error("response_lost");
      const value = await response.json();
      return { kind: "done", items: value.items };
    },
    createSkillSearch: (input, key) => call(`${base}/searches`, input, key),
    skillSearch: (id) => call(path(id)),
    readSkillSearch: (id, candidateId, etag, key) => call(`${path(id)}/read`, { candidateId }, key, etag),
    communitySkillSearch: (id, etag, key) => call(`${path(id)}/community`, {}, key, etag),
    cancelCommunitySkillSearch: (id, etag, key) => call(`${path(id)}/community/cancel`, {}, key, etag),
    cancelSkillSearch: (id, etag, key) => call(`${path(id)}/cancel`, {}, key, etag),
    previewSkillSearch: (id, selection) => call(`${path(id)}/preview`, selection),
    addSkillSearch: (id, selection, etag, key) => call(`${path(id)}/add`, selection, key, etag),
    skillFolders: (projectId) => call(`${base}/folders?${new URLSearchParams({ projectId })}`),
  };
}
