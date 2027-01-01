import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { expect, it } from "vitest";
import { templateDependencies } from "./scaffold";

it("names the same versions as the template the server scaffolds from", () => {
  const file = resolve(process.cwd(), "../config/templates/next-web/1.0.1/files/package.json");
  expect(JSON.parse(readFileSync(file, "utf8")).dependencies).toEqual(templateDependencies);
});
