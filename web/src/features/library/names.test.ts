import { expect, it } from "vitest";
import { stackName } from "./names";

it("uses proper names for known stacks and technologies and preserves unknown names", () => {
  expect(
    ["nextjs", "next", "nodejs", "node", "typescript", "nestjs", "postgresql", "react", "vue", "other"].map(
      stackName,
    ),
  ).toEqual([
    "Next.js",
    "Next.js",
    "Node.js",
    "Node.js",
    "TypeScript",
    "NestJS",
    "PostgreSQL",
    "React",
    "Vue",
    "other",
  ]);
});

it("names every stack that ships with the library", () => {
  const shipped = Object.keys(
    import.meta.glob("../../../../library/stacks/*/stack.yaml", { query: "?raw" }),
  ).map((path) => path.split("/").at(-2)!);
  expect(shipped).toContain("fastapi");
  expect(shipped.filter((id) => stackName(id) === id)).toEqual([]);
});
