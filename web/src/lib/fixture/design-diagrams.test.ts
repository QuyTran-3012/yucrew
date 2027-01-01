import { expect, it } from "vitest";
import { createHarness } from "./test-harness";
import { designSample } from "@/features/system-design/sample";
import { fixtureDiagram } from "./design-diagrams";

it.each(["en", "vi"] as const)("escapes names and draws connections and data in %s", (locale) => {
  const design = structuredClone(designSample);
  const component = design.components[0];
  if (!component) throw new Error("missing_component");
  component.name = "<script>alert(1)</script>";
  const html = fixtureDiagram(design, "architecture", locale);
  expect(html).toContain("&lt;script&gt;alert(1)&lt;/script&gt;");
  expect(html).not.toContain("<script>");
  expect(html).toContain("<svg");
  expect(html).toContain("<line");
  expect(fixtureDiagram(design, "erd", locale)).toContain("orders");
});

it("uses the saved artifact and denies another project", async () => {
  const h = createHarness({ scenario: "outside-stack" });
  const snapshot = await h.client.snapshot(h.projectId);
  const artifact = snapshot.artifacts.find((a) => a.content.kind === "system_design")!;
  expect(artifact).toBeDefined();
  expect(await h.client.designDiagram(h.projectId, artifact.data.id, "architecture", "vi")).toContain("<svg");
  await expect(
    h.client.designDiagram(h.foreignProjectId, artifact.data.id, "architecture", "en"),
  ).rejects.toThrow();
  await expect(h.client.designDiagram(h.projectId, "missing", "architecture", "en")).rejects.toThrow();
});
