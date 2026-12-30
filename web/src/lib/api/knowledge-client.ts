import type { KnowledgeAction, KnowledgeClient, KnowledgeResult } from "../studio-client";
import { apiError, jsonObject, stringField } from "./errors";

type Transport = {
  request(path: string, init?: RequestInit): Promise<Response>;
  json(response: Response): Promise<unknown>;
  token(): Promise<string>;
  forgetToken(): void;
  online(): boolean;
};
const enc = encodeURIComponent;
const base = (scope: string | null) =>
  scope === null ? "/api/v1/knowledge" : `/api/v1/projects/${enc(scope)}/knowledge`;
const query = (values: Record<string, unknown>) => {
  const set = Object.entries(values).filter(([, value]) => value !== undefined && value !== "");
  return set.length ? `?${new URLSearchParams(set.map(([key, value]) => [key, String(value)]))}` : "";
};

function route(input: KnowledgeAction): { path: string; body: Record<string, unknown> } {
  const seen = { revision: input.revision, digest: input.digest };
  const id = enc(input.id);
  const root = base(input.scope);
  switch (input.action) {
    case "draft":
      return {
        path: `${root}/sources/${id}/drafts`,
        body: { ...seen, title: input.title, tags: input.tags, body: input.body },
      };
    case "revoke_source":
      return { path: `${root}/sources/${id}/revoke`, body: { ...seen, reason: input.reason } };
    case "revoke_version":
      return { path: `${root}/versions/${id}/revoke`, body: { ...seen, reason: input.reason } };
    case "publish":
      return {
        path: `${root}/versions/${id}/publish`,
        body: { ...seen, sourceRevision: input.sourceRevision, acceptUnmeasured: input.acceptUnmeasured },
      };
    default:
      return { path: `${root}/versions/${id}/${input.action}`, body: seen };
  }
}

export function knowledgeApi({ request, json, token, forgetToken, online }: Transport): KnowledgeClient {
  async function answer(path: string) {
    const response = await request(path);
    const body = jsonObject(await json(response));
    if (!response.ok)
      throw apiError(response.status === 404 ? "missing" : (stringField(body, "code") ?? "response_lost"));
    if (!body) throw apiError("response_lost");
    return { response, body };
  }
  const read = async <T>(path: string) => (await answer(path)).body as T;
  const tagged = async <T>(path: string) => {
    const { response, body } = await answer(path);
    return { ...body, etag: response.headers.get("ETag") ?? "" } as T;
  };
  return {
    knowledgeSources: (scope, input = {}) => read(`${base(scope)}/sources${query(input)}`),
    knowledgeSource: (scope, id) => tagged(`${base(scope)}/sources/${enc(id)}`),
    knowledgeVersion: (scope, id) => tagged(`${base(scope)}/versions/${enc(id)}`),
    knowledgeProposals: (projectId, cursor) => read(`${base(projectId)}/proposals${query({ cursor })}`),
    async knowledgeCommand(input): Promise<KnowledgeResult> {
      if (!online()) return { kind: "refused", code: "offline" };
      const { path, body } = route(input);
      const response = await request(path, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "Idempotency-Key": input.idempotencyKey,
          "X-CSRF-Token": await token(),
          "If-Match": input.etag,
        },
        body: JSON.stringify(body),
      });
      const payload = jsonObject(await json(response));
      const kind = stringField(payload, "kind");
      const code = stringField(payload, "code");
      if (kind === "recorded") return { kind, value: jsonObject(payload!.value) ?? {} };
      if (kind === "pending") return { kind };
      if (kind === "stale" || kind === "precondition_required") return { kind: "stale" };
      if (code === "stale_digest" || code === "stale_revision") return { kind: "stale" };
      if (code === "invalid_csrf") {
        forgetToken();
        throw apiError("response_lost");
      }
      if (code) return { kind: "refused", code };
      throw apiError("response_lost");
    },
  };
}
