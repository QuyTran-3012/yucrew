import type { NewRequest, RequestView } from "../../studio-client";
export const requestDetails: Record<
  number,
  Pick<NewRequest, "description" | "touchesUi" | "touchesBackend" | "hasApprovedBaseline">
> = {
  1: {
    description:
      "Document the agent configuration fields and validate a bounded attempt count. Keep the default safe for a local workspace.",
    touchesUi: false,
    touchesBackend: true,
  },
  71: {
    description:
      "Giữ tiêu đề ghi chú tiếng Việt dài dễ đọc ở cả hai kích thước desktop. Dùng bộ ảnh chuẩn đã duyệt và giữ nguyên trình soạn thảo, thao tác bàn phím cùng cách hiển thị nội dung nhập vào.",
    touchesUi: true,
    touchesBackend: false,
    hasApprovedBaseline: true,
  },
  72: {
    description:
      "Search saved note titles and bodies from the existing search field. Reuse the approved layout and handle whitespace and case consistently.",
    touchesUi: true,
    touchesBackend: false,
    hasApprovedBaseline: true,
  },
  73: {
    description:
      "Require the workspace scope when resolving a shared-note link. A link must not expose a note owned by another workspace.",
    touchesUi: false,
    touchesBackend: true,
  },
  74: {
    description:
      "Replace the notebook list with a keyboard-friendly searchable switcher. Review ready, loading, empty and recoverable error states before implementation.",
    touchesUi: true,
    touchesBackend: false,
  },
  75: {
    description:
      "Show long note titles without clipping them in compact lists. Imported markup must remain literal text and keep the existing editor untouched.",
    touchesUi: true,
    touchesBackend: false,
    hasApprovedBaseline: true,
  },
  76: {
    description:
      "Serialize note content into a Markdown document with a heading and preserved body. Keep this change in the export formatter and its tests.",
    touchesUi: false,
    touchesBackend: true,
  },
  77: {
    description:
      "Reproduce the duplicate note created when the same draft is restored twice. Make restoration idempotent in the note store without changing the editor UI.",
    touchesUi: false,
    touchesBackend: true,
  },
  78: {
    description:
      "Extract filtering from the note list while preserving rendering and case-sensitive behavior. Keep existing tests and the approved appearance intact.",
    touchesUi: true,
    touchesBackend: false,
    hasApprovedBaseline: true,
  },
  79: {
    description:
      "Restore the last selected notebook when the workspace opens again. Fall back to the first readable notebook if the saved selection is unavailable.",
    touchesUi: true,
    touchesBackend: false,
    hasApprovedBaseline: true,
  },
};
const taskTitles: Record<number, string> = {
  1: "Document and validate bounded agent settings",
  72: "Search note titles and bodies consistently",
  73: "Enforce workspace scope for shared notes",
  74: "Build the approved notebook switcher",
  75: "Keep compact note titles readable",
  76: "Serialize notes as Markdown",
  77: "Restore a draft without duplicating a note",
  78: "Extract filtering without changing list behavior",
  79: "Restore the last readable notebook selection",
};
export function taskTitle(request: RequestView, index: number): string {
  if (request.data.key === "REQ-071")
    return [
      "Wrap long note titles safely",
      "Keep keyboard selection visible",
      "Cover long Vietnamese titles and imported markup",
    ][index];
  return taskTitles[Number(request.data.key.slice(4))] ?? request.title;
}
