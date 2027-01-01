import type { Locale } from "@/lib/i18n/provider";
import type { ManagerQuestion } from "@/lib/manager-work";

export function fixtureManagerQuestion(
  projectId: string,
  requestKey: string,
  locale: Locale,
): ManagerQuestion | null {
  if (projectId !== "fixture-workspace" || !["REQ-072", "REQ-078"].includes(requestKey)) return null;
  const l = (en: string, vi: string) => (locale === "vi" ? vi : en);
  if (requestKey === "REQ-078")
    return {
      id: "fixture-impact-question",
      revision: 1,
      etag: '"fixture-impact-question"',
      at: "2026-12-29T07:32:00Z",
      taskKey: null,
      stuck: "impact_outside_scope",
      tried: [],
      question: "impact_outside_question",
      options: [
        { id: "replan", label: "replan", effect: "replan", needsApproval: true },
        { id: "retry", label: "retry", effect: "retry", needsApproval: false },
        { id: "cancel", label: "cancel", effect: "cancel", needsApproval: false },
      ],
      stillRunning: [],
      answered: null,
      canAnswer: true,
    };
  return {
    id: "fixture-question",
    revision: 1,
    etag: '"fixture-question"',
    at: "2026-12-29T07:32:00Z",
    taskKey: "TASK-2",
    stuck: l(
      "The plan describes filtering by status, but the acceptance criteria describe filtering by date.",
      "Plan ghi lọc theo trạng thái, nhưng tiêu chí nghiệm thu nói lọc theo ngày.",
    ),
    tried: [
      l(
        "Read the original request again; it does not specify the filter.",
        "Đọc lại yêu cầu gốc; yêu cầu không nói rõ loại lọc.",
      ),
    ],
    question: l("How should notes be filtered?", "Bạn muốn lọc ghi chú theo gì?"),
    options: [
      {
        id: "status",
        label: l("Filter by status", "Lọc theo trạng thái"),
        effect: l("Follow the plan and correct the criteria.", "Làm theo plan và sửa lại tiêu chí cho khớp."),
        needsApproval: false,
      },
      {
        id: "date",
        label: l("Filter by date", "Lọc theo ngày"),
        effect: l(
          "Follow the criteria and change the filter in the plan.",
          "Làm theo tiêu chí và đổi phần lọc trong plan.",
        ),
        needsApproval: true,
      },
      {
        id: "both",
        label: l("Do both", "Làm cả hai"),
        effect: l("Add a task for the second filter.", "Thêm một task cho bộ lọc thứ hai."),
        needsApproval: true,
      },
    ],
    stillRunning: ["TASK-3"],
    answered: null,
    canAnswer: true,
  };
}
