import type { GitHubTokenClient } from "../github-token";
import { apiError, jsonObject } from "./errors";

type Transport = {
  request(path: string, init?: RequestInit): Promise<Response>;
  json(response: Response): Promise<unknown>;
  token(): Promise<string>;
};
const root = (id: string) => `/api/v1/projects/${encodeURIComponent(id)}`;
export function githubTokenApi({ request, json, token }: Transport): GitHubTokenClient {
  async function post<T>(
    project: string,
    suffix: string,
    body: unknown,
    key: string,
    etag?: string,
  ): Promise<T> {
    const response = await request(root(project) + suffix, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-CSRF-Token": await token(),
        "Idempotency-Key": key,
        ...(etag ? { "If-Match": etag } : {}),
      },
      body: JSON.stringify(body),
    });
    const payload = jsonObject(await json(response));
    if (response.ok && payload?.kind === "recorded") return payload.value as T;
    const reason = Array.isArray(payload?.reasons) ? payload.reasons[0] : payload?.code;
    throw apiError(typeof reason === "string" ? reason : "response_lost");
  }
  return {
    async githubTokenStatus(projectId, profileRef) {
      const response = await request(
        root(projectId) + `/github-token-status?profileRef=${encodeURIComponent(profileRef)}`,
      );
      const payload = await json(response);
      if (!response.ok) throw apiError("response_lost");
      return payload as Awaited<ReturnType<GitHubTokenClient["githubTokenStatus"]>>;
    },
    saveGitHubToken: (project, input, key, etag) => post(project, "/github-token-drafts", input, key, etag),
    removeGitHubToken: (project, profileRef, revision, key, etag) =>
      post(project, "/github-token-remove", { profileRef, revision }, key, etag),
  };
}
