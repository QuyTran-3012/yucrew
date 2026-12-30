import type { AssignmentRow, AssignmentsView } from "@/lib/assignments";

/**
 * Việc bị ảnh hưởng khi tắt một model, hoặc tắt hay gỡ cả tài khoản (model để trống).
 * Tính cả danh sách tự đặt có nhắc tới nó, lẫn việc để Tự động mà không còn lựa chọn nào khác.
 */
export function affectedRows(view: AssignmentsView, accountId: string, model?: string): AssignmentRow[] {
  const hit = (c: AssignmentRow["choices"][number]) =>
    c.accountId === accountId && (model === undefined || c.model === model);
  return view.rows.filter((row) => {
    if (!row.choices.some(hit)) return false;
    if (row.revision > 0) return true;
    // Stage theo vai trò đã được tính ở dòng của vai trò.
    if (row.scope === "stage") return false;
    const usable = row.choices.filter((c) => c.code === null);
    return usable.length > 0 && usable.every(hit);
  });
}
