import type { AgentDraftsClient } from "../agent-management";
import { apiError, jsonObject, stringField } from "./errors";

export type Transport = {
  request(path: string, init?: RequestInit): Promise<Response>;
  json(response: Response): Promise<unknown>;
  token(): Promise<string>;
};
const base = "/api/v1/agent-drafts";
export function agentDraftsApi({ request, json, token }: Transport): AgentDraftsClient {
  async function read<T>(path: string): Promise<T> {
    const response = await request(path);
    if (!response.ok) throw apiError(response.status === 404 ? "not_found" : "response_lost");
    return (await json(response)) as T;
  }
  const write = draftWriter({ request, json, token });
  return {
    agentDrafts: (cursor) => read(`${base}${cursor ? `?${new URLSearchParams({ cursor })}` : ""}`),
    agentDraft: (id) => read(`${base}/${encodeURIComponent(id)}`),
    createDraft: ({ stageId, changes, key }) =>
      write<{ id: string; revision: number }>(base, key, { stageId, changes }),
    editDraft: ({ id, changes, revision, etag, key }) =>
      write<{ id: string; revision: number }>(
        `${base}/${encodeURIComponent(id)}`,
        key,
        { changes, revision },
        etag,
      ),
    discardDraft: ({ id, revision, etag, key }) =>
      write<{ id: string; revision: number }>(
        `${base}/${encodeURIComponent(id)}/discard`,
        key,
        { revision },
        etag,
      ),
    rebaseDraft: ({ id, revision, etag, key }) =>
      write<{ id: string; revision: number }>(
        `${base}/${encodeURIComponent(id)}/rebase`,
        key,
        { revision },
        etag,
      ),
    checkDraft: ({ id, revision, etag, key }) =>
      write<{ id: string; revision: number }>(
        `${base}/${encodeURIComponent(id)}/check`,
        key,
        { revision },
        etag,
      ),
  };
}

export function draftWriter({ request, json, token }: Transport) {
  return async function write<T extends { revision: number }>(
    path: string,
    key: string,
    body: object,
    etag?: string,
  ): Promise<import("../agent-management").WriteResult<T>> {
    try {
      const headers: Record<string, string> = {
        "Content-Type": "application/json",
        "Idempotency-Key": key,
        "X-CSRF-Token": await token(),
      };
      if (etag) headers["If-Match"] = etag;
      const response = await request(path, { method: "POST", headers, body: JSON.stringify(body) });
      if (response.status === 404) return { kind: "not_found" };
      const value = jsonObject(await json(response));
      if (!value) return { kind: "result_unknown" };
      if (response.status === 422 && typeof value.code === "string")
        return { kind: "refused", code: value.code };
      if (value.kind === "recorded" && jsonObject(value.value))
        return { kind: "recorded", value: value.value as T };
      if (value.kind === "stale" && typeof value.current_revision === "number")
        return { kind: "stale", currentRevision: value.current_revision };
      if (value.kind === "conflict")
        return { kind: "conflict", code: stringField(value, "code") ?? "conflict" };
      return { kind: "result_unknown" };
    } catch {
      return { kind: "result_unknown" };
    }
  };
}
