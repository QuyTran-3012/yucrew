export const reasonCodes = [
  "cli_not_certified",
  "permission_mismatch",
  "rule_unavailable",
  "rule_invalid",
  "rule_conflict",
  "skill_unavailable",
  "skill_limit",
  "not_an_llm_stage",
  "stale_context",
  "artifact_invalid",
  "foreign_handoff",
  "context_too_large",
  "import_missing",
  "git_failed",
  "revision_missing",
  "tree_too_large",
  "protected",
  "path_missing",
  "symlink",
  "submodule",
  "too_large",
  "binary",
  "secret",
] as const;
const english = [
  "The command line tool has not been certified.",
  "The permissions do not match this stage.",
  "A required rule is unavailable.",
  "A rule has an invalid format.",
  "Required rules conflict.",
  "A required skill is unavailable.",
  "Too many skills were selected.",
  "This stage does not use AI.",
  "The source has changed since this context was prepared.",
  "A required input is missing or invalid.",
  "A handoff belongs to another task.",
  "The context is too large.",
  "An imported file is missing.",
  "The source could not be read.",
  "The saved revision is missing.",
  "The source tree is too large.",
  "This file is restricted and cannot be used.",
  "A source file is missing.",
  "A symbolic link cannot be used.",
  "A nested repository cannot be used.",
  "A source file is too large.",
  "A non-text file cannot be used.",
  "A file may contain sensitive information.",
];
const vietnamese = [
  "Công cụ dòng lệnh chưa được chứng nhận.",
  "Quyền không phù hợp với bước này.",
  "Thiếu quy tắc bắt buộc.",
  "Quy tắc sai định dạng.",
  "Các quy tắc bắt buộc mâu thuẫn.",
  "Kỹ năng bắt buộc chưa có.",
  "Đã chọn quá nhiều kỹ năng.",
  "Bước này không dùng AI.",
  "Nguồn đã thay đổi từ khi chuẩn bị ngữ cảnh.",
  "Đầu vào bắt buộc bị thiếu hoặc không hợp lệ.",
  "Bàn giao thuộc về công việc khác.",
  "Ngữ cảnh quá lớn.",
  "Thiếu file được nhập.",
  "Không đọc được nguồn.",
  "Không tìm thấy phiên bản đã lưu.",
  "Cây nguồn quá lớn.",
  "Không thể dùng file được bảo vệ.",
  "Thiếu file nguồn.",
  "Không thể dùng liên kết tượng trưng.",
  "Không thể dùng mô-đun con.",
  "File nguồn quá lớn.",
  "Không thể dùng file nhị phân.",
  "File có thể chứa thông tin bí mật.",
];
type Reasons = { [K in `context.reason.${(typeof reasonCodes)[number]}`]: string };
export const en = Object.fromEntries(
  reasonCodes.map((code, i) => [`context.reason.${code}`, english[i]]),
) as Reasons;
export const vi = Object.fromEntries(
  reasonCodes.map((code, i) => [`context.reason.${code}`, vietnamese[i]]),
) as Reasons;
export function blockedText(code: string, locale: string) {
  const known = reasonCodes.find((item) => item === code);
  return known
    ? (locale === "vi" ? vi : en)[`context.reason.${known}`]
    : locale === "vi"
      ? `Không thể chuẩn bị ngữ cảnh (${code}).`
      : `Could not prepare context (${code}).`;
}
export function selectionReason(code: string, locale: string) {
  const values: Record<string, [string, string]> = {
    instruction: ["Instruction file", "File hướng dẫn"],
    import: ["Included by an instruction file", "Được file hướng dẫn nhập"],
    required: ["Required", "Bắt buộc"],
    applies: ["Matches this stage", "Phù hợp với bước này"],
    deps_any: ["Dependencies do not match", "Thư viện không phù hợp"],
    task_files_any: ["Files do not match", "File không phù hợp"],
    request_any: ["Request does not match", "Yêu cầu không phù hợp"],
    signals_any: ["Project signs do not match", "Dấu hiệu dự án không phù hợp"],
    facts_any: ["Known facts do not match", "Dữ kiện đã biết không phù hợp"],
    facts_unknown: ["Required facts are not yet known", "Chưa biết dữ kiện cần thiết"],
    over_limit: [
      "Left out because the stage skill limit was reached",
      "Bị bỏ vì stage đã đạt giới hạn skill",
    ],
    replaced_by_repo: ["Replaced by a project skill", "Được thay bằng kỹ năng của dự án"],
    not_found: ["File not found", "Không tìm thấy file"],
    import_outside: ["Outside the project", "Nằm ngoài dự án"],
    conflict: ["Conflicts with another rule", "Mâu thuẫn với quy tắc khác"],
  };
  if (code.startsWith("required_by:"))
    return locale === "vi" ? "Cần cho kỹ năng khác" : "Required by another skill";
  const known = reasonCodes.find((value) => value === code);
  return (
    values[code]?.[locale === "vi" ? 1 : 0] ??
    (known ? blockedText(known, locale) : locale === "vi" ? "Không rõ lý do" : "Reason unavailable")
  );
}

export const screenText = {
  en: { error: "Agent and skill configuration is unavailable on the server." },
  vi: { error: "Cấu hình agent và kỹ năng hiện chưa có trên máy chủ." },
} as const;

export const partNames: Record<string, [string, string]> = {
  frame: ["Instruction frame", "Khung hướng dẫn"],
  prompt: ["Stage instructions", "Hướng dẫn giai đoạn"],
  output: ["Expected output", "Kết quả mong đợi"],
  rule: ["Rule", "Quy tắc"],
  skill: ["Skill", "Kỹ năng"],
  request: ["Request", "Yêu cầu"],
  artifact: ["Artifact", "Sản phẩm"],
  pack: ["Source context", "Ngữ cảnh nguồn"],
  task: ["Task", "Công việc"],
  slice: ["Selected source", "Nguồn đã chọn"],
  handoff: ["Handoff", "Bàn giao"],
  repair: ["Repair information", "Thông tin sửa lỗi"],
};

export const roleNames: Record<string, [string, string]> = {
  worker: ["Automatic", "Tự động"],
  human: ["Person", "Người"],
  analyst: ["Analyst", "Phân tích"],
  planner: ["Planner", "Lập kế hoạch"],
  tester: ["Tester", "Kiểm thử"],
  designer: ["Designer", "Thiết kế"],
  developer: ["Developer", "Phát triển"],
  reviewer: ["Reviewer", "Đánh giá"],
};

export const traceText = {
  en: {
    noData: "No data",
    more: "Show more",
    loading: "Loading…",
    error: "Could not load context.",
    fix: ", fix ",
    context: "Context",
    estimate: "estimated tokens",
    noActual: "no actual tokens yet",
    input: "in",
    output: "out",
    parts: "Prompt parts",
    rules: "Rules",
    skills: "Skills",
    omitted: "Left out",
    dropped: "Left out to fit the context limit",
    missing: "Skill unavailable",
    permissions: "Permissions",
    write: "Write",
    network: "Network",
    commands: "Commands",
    raw: "Raw outputs",
    download: "Download output",
    knowledge: "Knowledge passages",
    knowledgeSource: "Source",
    version: "version",
    used: "Used",
    leftOut: "Left out",
    passage: {
      token_limit: "it would exceed the token limit",
      window: "it does not fit the context window",
      revoked: "it was revoked",
      stale_digest: "its text changed",
      missing: "it no longer exists",
    },
    permission: {
      none: "None",
      output_only: "Output only",
      isolated_copy: "Write in a copy",
      approved: "Approved commands",
      sandbox_free: "Commands in isolation",
    },
  },
  vi: {
    noData: "Chưa có số liệu",
    more: "Xem thêm",
    loading: "Đang tải…",
    error: "Không tải được ngữ cảnh.",
    fix: ", hãy sửa ",
    context: "Ngữ cảnh",
    estimate: "token ước lượng",
    noActual: "chưa có token thực tế",
    input: "vào",
    output: "ra",
    parts: "Các phần lời nhắc",
    rules: "Quy tắc",
    skills: "Kỹ năng",
    omitted: "Đã bỏ qua",
    dropped: "Đã bỏ để vừa giới hạn ngữ cảnh",
    missing: "Kỹ năng chưa có",
    permissions: "Quyền",
    write: "Ghi",
    network: "Mạng",
    commands: "Lệnh",
    raw: "Tệp kết quả gốc",
    download: "Tải kết quả",
    knowledge: "Đoạn kiến thức",
    knowledgeSource: "Nguồn",
    version: "bản",
    used: "Đã dùng",
    leftOut: "Bị bỏ",
    passage: {
      token_limit: "vượt trần token",
      window: "không vừa cửa sổ ngữ cảnh",
      revoked: "đã bị thu hồi",
      stale_digest: "nội dung đã đổi",
      missing: "không còn tồn tại",
    },
    permission: {
      none: "Không",
      output_only: "Chỉ ghi kết quả",
      isolated_copy: "Ghi trong bản sao",
      approved: "Lệnh đã duyệt",
      sandbox_free: "Lệnh trong môi trường cách ly",
    },
  },
} as const;
