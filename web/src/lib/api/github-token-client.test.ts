import { expect, it, vi } from "vitest";
import { githubTokenApi } from "./github-token-client";

it("sends the token only in the POST body with CSRF, revision and idempotency", async () => {
  const request = vi.fn<(_path: string, _init?: RequestInit) => Promise<Response>>(async () =>
    Response.json({ kind: "recorded", value: { id: "draft", revision: 1, state: "pending" } }),
  );
  const client = githubTokenApi({ request, json: (response) => response.json(), token: async () => "csrf" });
  const secret = ["github", "pat", "a".repeat(32)].join("_");
  const input = {
    token: secret,
    profileRef: "default",
    canRead: true,
    canPush: true,
    canOpenPr: true,
    repositoryUrl: "https://github.com/example/repo",
    revision: 2,
  };
  const response = await client.saveGitHubToken("project", input, "same-key", '"default:2"');
  expect(response.state).toBe("pending");
  const [path, init] = request.mock.calls[0];
  expect(path).toBe("/api/v1/projects/project/github-token-drafts");
  expect(init?.headers).toMatchObject({
    "X-CSRF-Token": "csrf",
    "Idempotency-Key": "same-key",
    "If-Match": '"default:2"',
  });
  const body = JSON.parse(String(init?.body));
  const bodyMatches = body.token === secret;
  expect(bodyMatches).toBe(true);
  const leaked = JSON.stringify(response).includes(secret) || path.includes(secret);
  expect(leaked).toBe(false);
});

it("preserves the permission or push refusal code for the form", async () => {
  const client = githubTokenApi({
    request: async () => Response.json({ kind: "blocked", reasons: ["profile_busy"] }, { status: 422 }),
    json: (response) => response.json(),
    token: async () => "csrf",
  });
  await expect(client.removeGitHubToken("project", "default", 1, "key", "etag")).rejects.toThrow(
    "profile_busy",
  );
});
