import { readdirSync } from "node:fs";
import { join, relative } from "node:path";
import { expect, it } from "vitest";
import { knowledgeItems, systemItems, workspaceItems } from "./nav-items";
import { en } from "@/lib/i18n/en";
import { vi } from "@/lib/i18n/vi";

it("keeps the mockup pages in their menu groups and order in both languages", () => {
  expect(workspaceItems.slice(0, 6).map((item) => item.href)).toEqual([
    "/overview",
    "/manager",
    "/workspace/repositories",
    "/requests",
    "/runs",
    "/approvals",
  ]);
  expect(knowledgeItems.slice(0, 5).map((item) => item.href)).toEqual([
    "/workspace/runtime",
    "/workspace/assignments",
    "/workspace/skills",
    "/library",
    "/knowledge",
  ]);
  expect(systemItems.slice(0, 2).map((item) => item.href)).toEqual(["/admin/system", "/admin/settings"]);
  for (const item of [...workspaceItems, ...knowledgeItems, ...systemItems]) {
    expect(en[item.label]).toBeTruthy();
    expect(vi[item.label]).toBeTruthy();
  }
});

it("has a page for every menu link and accounts for every app route", () => {
  const root = join(process.cwd(), "src/app");
  function pages(directory: string): string[] {
    return readdirSync(directory, { withFileTypes: true }).flatMap((item) => {
      const path = join(directory, item.name);
      return item.isDirectory() ? pages(path) : item.name === "page.tsx" ? [path] : [];
    });
  }
  const routes = pages(root).map(
    (path) =>
      "/" +
      relative(root, path)
        .replace(/\(console\)\//, "")
        .replace(/\/?page\.tsx$/, ""),
  );
  const links = [...workspaceItems, ...knowledgeItems, ...systemItems].map((item) => item.href);
  for (const link of links) expect(routes).toContain(link);
  const standalone = [
    "/",
    "/login",
    "/diagnostics",
    "/first-run",
    "/projects/new",
    "/projects/[projectId]/library",
  ];
  for (const route of routes) {
    expect(
      standalone.includes(route) ||
        links.some((link) => link && (route === link || route.startsWith(`${link}/`))),
    ).toBe(true);
  }
});
