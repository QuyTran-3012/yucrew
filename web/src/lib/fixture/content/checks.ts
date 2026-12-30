import { taskFiles } from "./diffs";
import type { BrowserQa, ContextPack, DesignCheck, Verify } from "@/generated/contracts";
import type { RequestView } from "../../studio-client";
import { digest, requireSha } from "../state";
import { sourceTree, states, widths } from "./project";
export function screenshots() {
  return states.flatMap((state) =>
    widths.map((width) => ({
      comparison_key: ["/notes", state, `${width}x900`, "en", "light", "fixture-1"]
        .map(encodeURIComponent)
        .join("|"),
      path: `fixture/design/${state}-${width}.svg`,
      sha256: digest([state, width]),
    })),
  );
}
export function designCheck(revision: number, failed = false): DesignCheck {
  return {
    passed: !failed,
    axe: [],
    console_errors: [],
    hardcoded_values: failed
      ? [
          {
            file: "src/notes/notebook-menu.tsx",
            line: 18,
            value: "12px padding should use the spacing token",
          },
        ]
      : [],
    screenshots: screenshots(),
  };
}
export function browserQa(): BrowserQa {
  return {
    baseline_digest: digest("approved-notes-baseline"),
    passed: true,
    routes: screenshots().map((screenshot) => ({
      url: "/notes",
      screenshot,
      axe: [],
      console_errors: [],
      request_errors: [],
    })),
    visual_diff: screenshots().map((shot) => ({
      comparison_key: shot.comparison_key,
      expected_sha256: shot.sha256,
      actual_sha256: shot.sha256,
      ratio: 0,
      passed: true,
    })),
    criteria: [
      { id: "AC-3", result: "pass", note: "Simulated: no overflow at either desktop width" },
      { id: "AC-4", result: "pass", note: "Simulated owner observation: editor width is stable" },
    ],
  };
}
export function contextPack(r: RequestView): ContextPack {
  return {
    base_sha: requireSha(r.baseSha),
    config_digest: digest("notes-config-v1"),
    extractor_version: "fixture-1",
    size_bytes: 2048,
    summary:
      "Notes is a local notebook app. The list keeps note selection separate from the editor; imported titles are untrusted text.",
    tree: [...new Set([...sourceTree, ...[0, 1, 2].flatMap((slot) => taskFiles(r, slot))])],
    symbols: {
      "src/notes/note-list.tsx": ["NoteList", "selectNote"],
      "src/notes/filter-notes.ts": ["filterNotes"],
    },
    commands: {
      test: "npm test",
      typecheck: "npm run typecheck",
      lint: "npm run lint",
      build: "npm run build",
    },
    stack: {
      lang: ["TypeScript"],
      framework: [{ name: "React", version: "19" }],
      db: [],
      test: ["Vitest", "Playwright"],
      ui: ["CSS tokens"],
      signals: [],
    },
    rule_sources: [{ path: "AGENTS.md", sha256: digest("notes-rules") }],
    design_system: {
      token_sources: ["src/styles/tokens.css"],
      tokens: { "space.menu": "var(--spacing-4)" },
      components: [{ name: "Button", path: "src/ui/button.tsx" }],
      preview_mode: "static_html",
    },
  };
}
export function verify(r: RequestView, scope: Verify["scope"]): Verify {
  return {
    scope,
    snapshot_id: `snapshot-${r.data.request_id}`,
    head_sha: scope === "request" ? r.headSha : null,
    passed: true,
    commands: [
      {
        cmd: "npm test -- note-list",
        duration_s: 2.6,
        exit_code: 0,
        output_tail: "8 tests passed (Simulated)",
      },
      { cmd: "npm run typecheck", duration_s: 1.2, exit_code: 0, output_tail: "No type errors (Simulated)" },
      ...(scope === "request"
        ? [
            { cmd: "npm run lint", duration_s: 1.8, exit_code: 0, output_tail: "No lint errors (Simulated)" },
            {
              cmd: "npm run build",
              duration_s: 3.4,
              exit_code: 0,
              output_tail: "Production build succeeded (Simulated)",
            },
          ]
        : []),
    ],
    suites: [
      {
        id: "unit",
        executed: 8,
        passed: 8,
        failed: 0,
        skipped: 0,
        test_ids: [
          "literal-title",
          "keyboard-selection",
          "long-title",
          "draft-restore",
          "filter",
          "empty",
          "error",
          "selection",
        ],
      },
      {
        id: "layout-check",
        executed: 2,
        passed: 2,
        failed: 0,
        skipped: 0,
        test_ids: ["desktop-1440", "desktop-1024"],
      },
    ],
  };
}
