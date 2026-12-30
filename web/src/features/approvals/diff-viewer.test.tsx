import { render, screen, within } from "@testing-library/react";
import { expect, it } from "vitest";
import { DiffViewer } from "./diff-viewer";
it("groups files and calculates old/new lines from hunks with literal markers", () => {
  render(
    <DiffViewer
      text={
        "diff --git a/src/a.ts b/src/a.ts\n--- a/src/a.ts\n+++ b/src/a.ts\n@@ -12,2 +20,2 @@\n unchanged\n-old\n+<img src=x onerror=alert(1)>\ndiff --git a/b.ts b/b.ts\n--- a/b.ts\n+++ b/b.ts\n@@ -1 +1 @@\n-x\n+y"
      }
    />,
  );
  expect(screen.getByRole("heading", { name: "src/a.ts" })).toBeVisible();
  expect(screen.getByRole("heading", { name: "b.ts" })).toBeVisible();
  const row = screen.getByText("+<img src=x onerror=alert(1)>").closest("tr")!;
  expect(within(row).getByText("21")).toBeVisible();
  expect(row.cells[0]).toHaveClass("sticky", "left-0");
  expect(row.cells[1]).toHaveClass("sticky", "left-16");
  expect(within(row).getByText("Added line")).toHaveClass("sr-only");
  expect(screen.getByText("--- a/src/a.ts")).not.toHaveClass("text-danger");
  expect(document.querySelector("img")).toBeNull();
});
