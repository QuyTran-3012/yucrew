import { expect, it } from "vitest";
import { agentDraftsFixture } from "./agent-drafts";
import { agentManagementFixture } from "./agent-management";
import { agentSuggestionsFixture } from "./agent-suggestions";

it("creates a visible draft once and dismisses another suggestion", async () => {
  const registry = agentManagementFixture(
    () => [],
    () => new Date(0).toISOString(),
  );
  const drafts = agentDraftsFixture(registry.agentRegistry);
  const client = agentSuggestionsFixture(drafts.createDraft, registry.agentRegistry);
  const page = await client.agentSuggestions({ stage: "implement" });
  const learn = page.items.find((item) => item.id === "learn")!;
  const command = { id: learn.id, revision: learn.revision, etag: learn.etag, key: "one" };
  const result = await client.draftSuggestion(command);
  expect(result.kind).toBe("recorded");
  expect(await client.draftSuggestion(command)).toEqual(result);
  expect((await drafts.agentDrafts()).items).toHaveLength(1);
  const statistics = page.items.find((item) => item.id === "statistics")!;
  expect(
    await client.draftSuggestion({
      id: statistics.id,
      revision: statistics.revision,
      etag: statistics.etag,
      key: "two",
    }),
  ).toEqual({ kind: "conflict", code: "draft_exists" });
  expect(
    (
      await client.dismissSuggestion({
        id: statistics.id,
        revision: statistics.revision,
        etag: statistics.etag,
        key: "three",
      })
    ).kind,
  ).toBe("recorded");
  expect(
    (await client.agentSuggestions({ stage: "implement" })).items.some((item) => item.id === statistics.id),
  ).toBe(false);
});
