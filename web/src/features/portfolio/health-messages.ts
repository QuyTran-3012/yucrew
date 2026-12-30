import { formatRelativeTime } from "@/lib/format";

type Locale = "en" | "vi";
type Params = Record<string, string | number | null>;

const base = {
  en: {
    worker_lost: "The worker has stopped reporting.",
    worker_never: "The worker has never reported.",
    paused: "The service is paused.",
    unclaimed: "Jobs are waiting, but no worker takes them.",
    ready: "Everything is ready.",
    waiting: "Approvals are pending.",
    none: "No approvals are pending.",
    limit_reached: "The token limit is reached.",
    usage_unknown: "Token usage is unavailable.",
    no_limit: "There is no token limit.",
    near_limit: "Token usage is close to the limit.",
    within_limit: "Token usage is within the limit.",
    no_binding: "No repository is connected.",
    operations_failed: "The last three repository operations failed.",
    operation_failed: "The last repository operation failed.",
    no_operation: "No template operation has run.",
    failed: "The last template operation failed.",
    unknown: "The template operation result is not known.",
    worker_silent: "The worker is not reporting.",
    no_enabled_cli: "No CLI is turned on.",
    cli_unusable: "Some CLIs cannot be used.",
    quota_wait: "Requests are waiting for quota.",
    disk_low: "Disk space is low.",
    not_configured: "Rules and skills are not set up.",
    skill_unavailable: "Some skills are unavailable.",
    no_run: "No evaluation has run for this version.",
    passed: "The evaluation passed.",
    evaluation_failed: "The evaluation did not pass.",
    learning_overdue: "Learning is overdue for merged requests.",
    no_knowledge: "There is no knowledge data.",
    no_attempt: "No quality check has run.",
    infrastructure_error: "Quality checks encountered infrastructure errors.",
    source_unavailable: "The data source cannot be reached.",
  },
  vi: {
    worker_lost: "Worker đã ngừng báo trạng thái.",
    worker_never: "Worker chưa từng báo trạng thái.",
    paused: "Dịch vụ đang tạm dừng.",
    unclaimed: "Có job đang chờ mà chưa worker nào nhận.",
    ready: "Mọi thứ sẵn sàng.",
    waiting: "Các lượt duyệt đang chờ.",
    none: "Không có lượt duyệt nào đang chờ.",
    limit_reached: "Đã hết hạn mức token.",
    usage_unknown: "Chưa có số liệu token.",
    no_limit: "Không có hạn mức token.",
    near_limit: "Token gần đạt hạn mức.",
    within_limit: "Token vẫn trong hạn mức.",
    no_binding: "Chưa kết nối repository.",
    operations_failed: "Ba thao tác repository gần nhất đều hỏng.",
    operation_failed: "Thao tác repository gần nhất bị hỏng.",
    no_operation: "Chưa chạy thao tác template.",
    failed: "Thao tác template gần nhất bị hỏng.",
    unknown: "Chưa rõ kết quả thao tác template.",
    worker_silent: "Worker không báo trạng thái.",
    no_enabled_cli: "Chưa bật CLI nào.",
    cli_unusable: "Một số CLI không dùng được.",
    quota_wait: "Có yêu cầu đang chờ quota.",
    disk_low: "Dung lượng đĩa thấp.",
    not_configured: "Chưa cấu hình rule và skill.",
    skill_unavailable: "Một số skill không dùng được.",
    no_run: "Chưa đánh giá phiên bản này.",
    passed: "Đánh giá đã đạt.",
    evaluation_failed: "Đánh giá không đạt.",
    learning_overdue: "Việc học từ yêu cầu đã merge bị quá hạn.",
    no_knowledge: "Chưa có dữ liệu kiến thức.",
    no_attempt: "Chưa chạy kiểm tra chất lượng.",
    infrastructure_error: "Kiểm tra chất lượng gặp lỗi hạ tầng.",
    source_unavailable: "Không đọc được nguồn dữ liệu.",
  },
} as const;

export const healthMessages = { en: { reasons: base.en }, vi: { reasons: base.vi } };

function number(value: string | number | null | undefined) {
  return value === null || value === undefined ? null : Number(value);
}
function date(value: string | number | null | undefined, locale: Locale) {
  if (value === null || value === undefined || !Number.isFinite(Date.parse(String(value)))) return null;
  return new Date(String(value)).toLocaleString(locale, {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  });
}
function count(value: number, singular: string, locale: Locale) {
  return `${value} ${locale === "en" && value !== 1 ? `${singular}s` : singular}`;
}

export function healthReason(locale: Locale, group: string, code: string, params: Params) {
  if (!Object.hasOwn(base[locale], code)) return code;
  const n = (key: string) => number(params[key]);
  const d = (key: string) => date(params[key], locale);
  if (group === "workflow" && code === "paused" && n("running") !== null && n("queued") !== null)
    return locale === "en"
      ? `Paused: ${n("running")} running, ${n("queued")} queued`
      : `Đang tạm dừng: ${n("running")} đang chạy, ${n("queued")} xếp hàng`;
  if (group === "workflow" && code === "unclaimed" && n("count") !== null)
    return locale === "en"
      ? `${count(n("count")!, "job", locale)} waiting, but no worker takes ${n("count") === 1 ? "it" : "them"}`
      : `${n("count")} job đang chờ mà chưa worker nào nhận`;
  if (group === "workflow" && code === "worker_lost" && d("lastSeenAt"))
    return locale === "en"
      ? `The worker stopped reporting, last seen ${d("lastSeenAt")}`
      : `Worker ngừng báo trạng thái, lần cuối ${d("lastSeenAt")}`;
  if (group === "workflow" && code === "ready" && n("running") !== null && n("queued") !== null)
    return locale === "en"
      ? `${n("running")} running, ${n("queued")} queued`
      : `${n("running")} đang chạy, ${n("queued")} xếp hàng`;
  if (group === "approvals" && code === "waiting" && n("count") !== null) {
    const oldest = params.oldestAt
      ? formatRelativeTime(String(params.oldestAt), locale).replace(" ago", "")
      : null;
    return locale === "en"
      ? `${n("count")} wait${n("count") === 1 ? "s" : ""} for you${oldest ? `, oldest ${oldest}` : ""}`
      : `${n("count")} lượt chờ bạn${oldest ? `, lâu nhất ${oldest}` : ""}`;
  }
  if (group === "sandbox" && code === "ready" && n("used") !== null && n("total") !== null)
    return locale === "en"
      ? `${n("used")} of ${n("total")} slots in use`
      : `Đang dùng ${n("used")} trên ${n("total")} chỗ`;
  if (group === "cli" && code === "ready" && n("count") !== null)
    return locale === "en"
      ? `${count(n("count")!, "account", locale)} ready`
      : `${n("count")} tài khoản dùng được`;
  if (group === "cli" && code === "cli_unusable" && n("count") !== null)
    return locale === "en"
      ? `${n("count")} CLI${n("count") === 1 ? " is" : "s are"} unavailable`
      : `${n("count")} CLI không dùng được`;
  if (group === "cli" && code === "quota_wait" && n("count") !== null) {
    const next = d("nextTryAt");
    return locale === "en"
      ? `${n("count")} request${n("count") === 1 ? "" : "s"} wait${n("count") === 1 ? "s" : ""} for quota${next ? `, next try ${next}` : ""}`
      : `${n("count")} yêu cầu chờ quota${next ? `, thử lại ${next}` : ""}`;
  }
  if (
    group === "cost" &&
    ["within_limit", "near_limit", "limit_reached"].includes(code) &&
    n("percent") !== null
  )
    return locale === "en"
      ? `${Math.round(n("percent")!)}% of today's limit`
      : `${Math.round(n("percent")!)}% hạn mức hôm nay`;
  if (group === "rules_skills" && code === "ready" && n("skills") !== null)
    return locale === "en"
      ? `${n("skills")} skills, all available`
      : `${n("skills")} skill, tất cả đều dùng được`;
  if (
    group === "rules_skills" &&
    code === "skill_unavailable" &&
    n("skills") !== null &&
    n("unavailable") !== null
  )
    return locale === "en"
      ? `${n("unavailable")} of ${n("skills")} skills unavailable`
      : `${n("unavailable")} trên ${n("skills")} skill không dùng được`;
  if (group === "github" && code === "ready") {
    const checked = d("lastCheckedAt");
    if (checked) return locale === "en" ? `Last checked ${checked}` : `Kiểm tra lần cuối ${checked}`;
  }
  if (group === "quality" && code === "ready" && n("count") !== null)
    return locale === "en"
      ? `Last ${n("count")} checks finished`
      : `${n("count")} lần kiểm gần nhất đều chạy xong`;
  if (group === "knowledge" && code === "ready" && n("sources") !== null && n("runs") !== null)
    return locale === "en"
      ? `${n("sources")} sources, ${n("runs")} runs`
      : `${n("sources")} nguồn, ${n("runs")} lượt chạy`;
  if (group === "knowledge" && code === "learning_overdue" && n("count") !== null)
    return locale === "en"
      ? `${n("count")} merged request${n("count") === 1 ? "" : "s"} need learning`
      : `${n("count")} yêu cầu đã merge cần học`;
  if (group === "quality" && code === "infrastructure_error" && n("count") !== null)
    return locale === "en"
      ? `${n("count")} quality check${n("count") === 1 ? "" : "s"} hit infrastructure errors`
      : `${n("count")} lần kiểm tra gặp lỗi hạ tầng`;
  return base[locale][code as keyof typeof base.en];
}
