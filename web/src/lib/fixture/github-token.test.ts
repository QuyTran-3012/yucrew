import { expect, it } from "vitest";
import { githubTokenFixture } from "./github-token";

it("persists metadata and permissions across reloads without persisting the token", async () => {
  const values = new Map<string, string>();
  const storage = {
    getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => {
      values.set(key, value);
    },
  };
  const check = (project: string) => {
    if (project !== "project") throw Error("project_unavailable");
  };
  const client = githubTokenFixture(check, storage);
  const secret = ["github", "pat", "b".repeat(32)].join("_");
  const input = {
    token: secret,
    profileRef: "new-profile",
    canRead: true,
    canPush: true,
    canOpenPr: false,
    repositoryUrl: "https://github.com/example/repo",
  };
  const saved = await client.saveGitHubToken("project", input, "key");
  const reloaded = githubTokenFixture(check, storage);
  expect(await reloaded.saveGitHubToken("project", input, "key")).toEqual(saved);
  const status = await reloaded.githubTokenStatus("project", "new-profile");
  expect(status.stored).toBe(true);
  expect(reloaded.tokenPermissions("project", "new-profile")).toEqual({
    can_read: true,
    can_push: true,
    can_open_pr: false,
  });
  const leaked = [...values.values()].some((value) => value.includes(secret));
  expect(leaked).toBe(false);
  await expect(reloaded.githubTokenStatus("hidden", "new-profile")).rejects.toThrow("project_unavailable");
  await reloaded.removeGitHubToken("project", "new-profile", status.revision, "remove-key", status.etag);
  expect((await reloaded.githubTokenStatus("project", "new-profile")).stored).toBe(false);
});
