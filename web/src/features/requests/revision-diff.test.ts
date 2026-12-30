import { expect, it } from "vitest";
import { createHarness } from "@/lib/fixture/test-harness";
import { designChanges } from "./revision-diff";

it("names changed design tokens, components, screenshots, and spec", async () => {
  const harness = createHarness();
  const snapshot = await harness.client.snapshot(harness.projectId);
  const request = snapshot.requests.find((item) => item.data.key === "REQ-074")!;
  const [before, after] = request.designs;
  const beforeArtifacts = snapshot.artifacts.filter((artifact) =>
    before.artifactIds.includes(artifact.data.id),
  );
  const afterArtifacts = structuredClone(
    snapshot.artifacts.filter((artifact) => after.artifactIds.includes(artifact.data.id)),
  );
  for (const artifact of afterArtifacts) {
    if (artifact.content.kind === "tokens") artifact.content.value.used["space.menu"] = "var(--spacing-8)";
    if (artifact.content.kind === "prototype") artifact.content.value.components.reused.push("NewButton");
    if (artifact.content.kind === "design_check")
      artifact.content.value.screenshots[0].sha256 = "b".repeat(64);
    if (artifact.content.kind === "text" && artifact.data.kind === "design_spec")
      artifact.content.value += " Revised";
  }
  expect(designChanges(beforeArtifacts, afterArtifacts)).toEqual({
    tokens: ["space.menu"],
    components: ["NewButton"],
    screenshots: [expect.stringMatching(/^\/notes · ready · \d+x900 · en · light$/)],
    spec: true,
  });
});
