export const projectNames: Record<string, string> = {
  "fixture-workspace": "Notes",
  "fixture-sandbox": "Agent Kit",
  "fixture-reading": "Reading List",
};
export const FIXTURE_NOW = "2026-12-23T12:00:00Z";
export const requestTitles: Record<number, string> = {
  1: "Document and validate the agent configuration format",
  71: "Cải thiện khả năng đọc và rà soát kế hoạch thay đổi với nội dung tiếng Việt đầy đủ dấu trên màn hình có chiều rộng giới hạn",
  72: "Add search across saved notes",
  73: "Restrict shared-note links to their workspace",
  74: "Design the notebook switcher",
  75: "Keep note titles readable in compact lists",
  76: "Export notes as Markdown",
  77: "Reproduce a duplicate note after restoring a draft",
  78: "Separate note filtering from list rendering",
  79: "Remember the last selected notebook",
};
export const planFeedback =
  "Keep the existing note editor unchanged; add a separate regression test for long Vietnamese titles and keyboard navigation.";
export const designSpec =
  "Notebook switcher: reuse the existing header and button. Add a searchable notebook menu with clear keyboard focus, a loading placeholder, an empty state with an add-notebook action, and a recoverable error. Keep the note editor width stable. These static HTML previews are Simulated and will be rebuilt as application components after approval.";
export const requirements =
  "People need to read long note titles and switch notebooks without losing their current note. Preserve existing keyboard navigation and saved drafts. Escape all imported title text. Keep changes within the listed files; do not change persistence or add a network dependency.";
export const sourceTree = [
  "src/notes/note-list.tsx",
  "src/notes/filter-notes.ts",
  "src/notes/note-row.tsx",
  "src/notes/note-editor.tsx",
  "src/styles/tokens.css",
  "tests/note-list.test.ts",
  "tests/note-keyboard.test.ts",
  "tests/note-rendering.test.ts",
];
export const states = ["ready", "loading", "empty", "error"];
export const widths = [1440, 1024];
export { longPath, diffFiles, unifiedDiff, diffForTask } from "./diffs";

export const mergeCheckCodes = [
  "required_suites",
  "branch_up_to_date",
  "match_head_commit",
  "protected_branch",
];
