import type { Locale } from "@/lib/i18n/provider";
import { en, vi } from "./messages";

const sharedCodes: Record<string, readonly [string, string]> = Object.fromEntries(
  Object.entries(en)
    .filter(([key]) => key.startsWith("runs.block.") || key.startsWith("runs.error."))
    .map(([key, value]) => [key.replace(/^runs\.(block|error)\./, ""), [value, vi[key as keyof typeof vi]]]),
);

export const managerCodes: Record<string, readonly [string, string]> = {
  ...sharedCodes,
  impact_outside_scope: [
    "A place that uses the changed code is in a file outside the approved files.",
    "Một nơi dùng phần mã đã đổi nằm trong file ngoài phạm vi đã duyệt.",
  ],
  impact_outside_question: ["What should YuCrew do?", "YuCrew nên làm gì?"],
  dependency_cancelled: ["A required request was cancelled.", "Một yêu cầu cần trước đã bị hủy."],
  manager_fallback: ["The Manager needs an owner decision.", "Manager cần quyết định của chủ dự án."],
  manager_case_stopped: ["The Manager reached its limit.", "Manager đã chạm giới hạn xử lý."],
  manager_question: ["What should happen next?", "Bạn muốn xử lý tiếp thế nào?"],
  per_task: ["The task has used its Manager tries.", "Task đã hết lượt xử lý của Manager."],
  per_request: ["The request has used its Manager tries.", "Yêu cầu đã hết lượt xử lý của Manager."],
  budget: ["The available budget is exhausted.", "Hạn mức hiện có đã hết."],
  agent_version_unknown: [
    "The AI setup for this request could not be confirmed.",
    "Chưa xác nhận được cấu hình AI dùng cho yêu cầu này.",
  ],
  budget_time: ["The allowed running time is used up.", "Đã hết thời gian chạy cho phép."],
  invalid_task_dependencies: [
    "The plan's task dependencies need to be corrected.",
    "Cần sửa thứ tự phụ thuộc giữa các công việc trong kế hoạch.",
  ],
  unsupported_stage: [
    "This workflow step cannot run with the current setup.",
    "Cấu hình hiện tại chưa chạy được bước này của quy trình.",
  ],
  input_missing: [
    "Information needed to run this step is missing.",
    "Còn thiếu thông tin cần thiết để chạy bước này.",
  ],
  busy: ["All assigned accounts are busy.", "Các tài khoản được phân công đều đang bận."],
  disabled: ["The Manager is switched off.", "Manager đang tắt."],
  action_not_allowed: ["This action is not permitted.", "Thao tác này không được phép."],
  evidence_missing: ["The failure has no usable evidence.", "Chưa có bằng chứng dùng được cho lỗi này."],
  guidance_out_of_scope: [
    "The proposed guidance exceeds the approved scope.",
    "Chỉ dẫn đề xuất vượt phạm vi đã duyệt.",
  ],
  invalid_target: [
    "The proposed task cannot be retried here.",
    "Không thể chạy lại task đề xuất ở bước này.",
  ],
  lease_lost: ["The Manager lost its execution lease.", "Manager đã mất quyền thực thi của lượt này."],
  manager_no_choice: ["The Manager needs your decision.", "Manager cần bạn quyết định."],
  no_choice: ["No permitted alternative is available.", "Không còn cách khác trong phạm vi được phép."],
  no_account: ["No assigned account is available.", "Chưa có tài khoản được phân công dùng được."],
  needs_signin: ["An account needs sign-in.", "Tài khoản cần đăng nhập lại."],
  model_missing: ["The assigned model is unavailable.", "Model được phân công chưa dùng được."],
  model_off: ["The assigned model is disabled.", "Model được phân công đang tắt."],
  quota: ["The account quota is exhausted.", "Tài khoản đã hết hạn mức."],
  rate_limited: ["The account is temporarily rate limited.", "Tài khoản đang bị giới hạn tần suất."],
  no_answer: ["The Manager returned no answer.", "Manager chưa trả về câu trả lời."],
  no_progress: ["Recent fixes made no progress.", "Các lần sửa gần đây chưa có tiến triển."],
  not_check: ["This action requires a check stage.", "Thao tác này cần một bước kiểm tra."],
  reconciliation_required: [
    "The previous runtime has not been confirmed stopped.",
    "Chưa xác nhận tiến trình trước đã dừng.",
  ],
  refused: ["The proposed action was refused.", "Thao tác đề xuất đã bị từ chối."],
  repeated: ["This approach was already tried on the same failure.", "Cách này đã được thử trên cùng lỗi."],
  request_changed: ["The request has changed.", "Yêu cầu đã thay đổi."],
  rerun_used: ["This check has already been rerun.", "Bài kiểm này đã được chạy lại."],
  task_done: ["The task cannot be split in its current state.", "Không thể chia task ở trạng thái hiện tại."],
  ticket_empty: ["The diagnosis ticket was empty.", "Phiếu chẩn đoán bị trống."],
  ticket_invalid: ["The diagnosis ticket was invalid.", "Phiếu chẩn đoán không hợp lệ."],
  ticket_too_long: ["The diagnosis ticket exceeded its size limit.", "Phiếu chẩn đoán vượt giới hạn độ dài."],
  timeout: ["The Manager timed out.", "Manager đã hết thời gian xử lý."],
  unknown: ["The previous result is uncertain.", "Chưa chắc chắn về kết quả trước."],
  unsafe_option: [
    "A proposed option exceeded the permitted scope.",
    "Một lựa chọn đề xuất vượt phạm vi được phép.",
  ],
  account_changed: ["The account changed before execution.", "Tài khoản đã đổi trước khi thực thi."],
  protocol: [
    "The provider response could not be confirmed.",
    "Chưa xác nhận được phản hồi của nhà cung cấp.",
  ],
  approval_required: ["Approval is required before work can continue.", "Cần phê duyệt trước khi tiếp tục công việc."],
  approval_scope: [
    "The approval does not cover this work; the owner must approve it.",
    "Bản duyệt không bao gồm công việc này; chủ dự án cần duyệt.",
  ],
  split: ["Split", "Đã chia nhỏ"],
  security_high: [
    "A serious security finding needs your decision.",
    "Phát hiện bảo mật nghiêm trọng cần bạn quyết định.",
  ],
  manager_action_refused: ["The action was refused.", "Hành động đã bị từ chối."],
  approval_invalid: ["The approval is no longer valid.", "Bản duyệt không còn hiệu lực."],
  retry_with_guidance: ["Retried with guidance", "Đã chạy lại với chỉ dẫn"],
  stronger_model: ["Tried a stronger model", "Đã thử model mạnh hơn"],
  other_cli: ["Tried another CLI", "Đã thử CLI khác"],
  back_to_task: ["Returned to the source task", "Đã quay lại task gây lỗi"],
  split_tasks: ["Split the remaining tasks", "Đã chia các task còn lại"],
  prepare_environment: ["Prepared the environment again", "Đã chuẩn bị lại môi trường"],
  rerun_check: ["Ran the check again", "Đã chạy lại bài kiểm"],
  wait_and_check: ["Waited and checked again", "Đã chờ và kiểm tra lại"],
  ask_owner: ["Asked the owner", "Đã hỏi chủ dự án"],
  stopped: ["Stopped for a decision", "Đã dừng để chờ quyết định"],
};

export function managerText(value: string, locale: Locale): string {
  return Object.hasOwn(managerCodes, value) ? managerCodes[value][locale === "vi" ? 1 : 0] : value;
}

const fixedOptions: Record<string, readonly [string, string, string, string]> = {
  retry: [
    "Try once more",
    "Thử thêm một lần",
    "Retry this task with your note and a fresh set of task tries.",
    "Chạy lại task với ghi chú của bạn và số lượt thử mới cho task.",
  ],
  replan: [
    "Change the plan",
    "Đổi kế hoạch",
    "Return to planning; the new plan needs your approval.",
    "Quay lại lập kế hoạch; bản mới cần bạn duyệt.",
  ],
  cancel: ["Cancel request", "Hủy yêu cầu", "Stop this request.", "Dừng yêu cầu này."],
};

export function managerOption(option: { id: string; label: string; effect: string }, locale: Locale) {
  const words =
    Object.hasOwn(fixedOptions, option.id) && option.label === option.id && option.effect === option.id
      ? fixedOptions[option.id]
      : null;
  return words ? { label: words[locale === "vi" ? 1 : 0], effect: words[locale === "vi" ? 3 : 2] } : option;
}
