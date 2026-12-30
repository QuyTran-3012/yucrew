import { useSyncExternalStore } from "react";

const query = "(min-width: 1400px)";
function subscribeWidth(callback: () => void) {
  const media = window.matchMedia?.(query);
  media?.addEventListener("change", callback);
  return () => media?.removeEventListener("change", callback);
}
function wideSnapshot() {
  return window.matchMedia?.(query).matches ?? false;
}
export function useWideAsk() {
  return useSyncExternalStore(subscribeWidth, wideSnapshot, () => false);
}

export const messages = {
  en: {
    you: "You",
    kept: "Your question is kept. Stages are not affected.",
    tryAgain: "Try again",
    less: "Show less",
    clipboard: "Could not copy to the clipboard.",
    heldBack: "The draft text was held back because it could not be checked reliably. Ask again.",
    heldSecret: "The draft text was held back because it looks like it contains a secret.",
    table: "Table",
    firstRows: "Only the first rows are shown.",
    viewDetails: "View details",
    closeDetails: "Close",
    moreRows: "more",
    source: "Source",
    sourceGone: "Source no longer available",
    yes: "Yes",
    no: "No",
    draftConflict: "This stage already has a draft. Approve or discard it first.",
    draftNotFound: "This draft is no longer available.",
    draftUnknown: "The result is unknown. Try again.",
    draftRefused: "The draft was refused.",
    working: "Reading YuCrew data",
    stop: "Stop",
    stopped: "Stopped. No answer was saved.",
    hidden: "This answer is no longer available.",
    failed: "The question could not be answered. Try again or check Manager.",
    noSource: "No source",
    sources: "Sources",
    noData: "No data",
    tooFew: "Too few runs",
    maybe: "Likely reason, not confirmed",
    draft: "Use as draft",
    draftCreated: "Draft created",
    draftNote: "Review the draft before activation. Changes apply to every project.",
    open: "Open",
    show: "Show the full answer",
    copy: "Copy as Markdown",
    download: "Download .md",
    unavailable: "The answer is no longer available.",
    again: "Ask again",
    noAI: "no AI used",
    unknown: "tokens not known yet",
    saved: "Saved answer from",
    unchanged: "The data has not changed. 0 tokens",
    more: "more",
    asOf: "Data as of",
  },
  vi: {
    you: "Bạn",
    kept: "Câu hỏi vẫn còn. Các stage không bị ảnh hưởng.",
    tryAgain: "Thử lại",
    less: "Thu gọn",
    clipboard: "Không thể sao chép vào bộ nhớ tạm.",
    heldBack: "Nội dung bản nháp bị giữ lại vì không kiểm tra chắc chắn được. Hãy hỏi lại.",
    heldSecret: "Nội dung bản nháp bị giữ lại vì có vẻ chứa thông tin bí mật.",
    table: "Bảng",
    firstRows: "Chỉ hiện các dòng đầu.",
    viewDetails: "Xem chi tiết",
    closeDetails: "Đóng",
    moreRows: "dòng nữa",
    source: "Nguồn",
    sourceGone: "Nguồn không còn",
    yes: "Có",
    no: "Không",
    draftConflict: "Stage này đang có bản nháp. Hãy duyệt hoặc bỏ bản đó trước.",
    draftNotFound: "Bản nháp không còn khả dụng.",
    draftUnknown: "Chưa rõ kết quả. Hãy thử lại.",
    draftRefused: "Bản nháp đã bị từ chối.",
    working: "Đang đọc dữ liệu YuCrew",
    stop: "Dừng",
    stopped: "Đã dừng. Không lưu câu trả lời.",
    hidden: "Câu trả lời không còn khả dụng.",
    failed: "Không thể trả lời câu hỏi. Hãy thử lại hoặc kiểm tra Manager.",
    noSource: "Không có nguồn",
    sources: "Nguồn",
    noData: "Chưa có số liệu",
    tooFew: "Chưa đủ lượt",
    maybe: "Có thể do, chưa chắc chắn",
    draft: "Dùng làm bản nháp",
    draftCreated: "Đã tạo bản nháp",
    draftNote: "Xem lại bản nháp trước khi kích hoạt. Thay đổi áp dụng cho mọi project.",
    open: "Mở",
    show: "Hiện toàn bộ câu trả lời",
    copy: "Sao chép Markdown",
    download: "Tải .md",
    unavailable: "Câu trả lời không còn khả dụng.",
    again: "Hỏi lại",
    noAI: "không dùng AI",
    unknown: "chưa biết số token",
    saved: "Câu trả lời đã lưu từ",
    unchanged: "Dữ liệu không thay đổi. 0 token",
    more: "nguồn khác",
    asOf: "Dữ liệu lúc",
  },
} as const;

const reasons: Record<string, [string, string]> = {
  busy: [
    "Waiting for an available account. Stages have priority; your question will run automatically.",
    "Đang chờ tài khoản rảnh. Stage được ưu tiên, câu hỏi sẽ tự chạy.",
  ],
  no_account: [
    "No account is signed in and no API key is configured. Add one in Accounts & models.",
    "Chưa có tài khoản nào đăng nhập và chưa có API key. Thêm ở Tài khoản và model.",
  ],
  needs_signin: [
    "The account needs attention. Check it in Accounts & models.",
    "Tài khoản cần xử lý. Hãy kiểm tra trong Tài khoản và model.",
  ],
  model_missing: [
    "The model is unavailable. Check the account in Accounts & models.",
    "Model không khả dụng. Hãy kiểm tra tài khoản trong Tài khoản và model.",
  ],
  model_off: [
    "The model is turned off. Enable it in Accounts & models.",
    "Model đã tắt. Hãy bật model trong Tài khoản và model.",
  ],
  quota: ["The account quota is exhausted. Try again later.", "Tài khoản đã hết quota. Hãy thử lại sau."],
  rate_limited: [
    "The provider limited requests. Try again later.",
    "Nhà cung cấp giới hạn lượt gọi. Hãy thử lại sau.",
  ],
  key: [
    "The API key was refused. Check the account in Accounts & models.",
    "Key API bị từ chối. Hãy kiểm tra tài khoản trong Tài khoản và model.",
  ],
  money: [
    "The provider account has insufficient funds. Check it in Accounts & models.",
    "Tài khoản nhà cung cấp thiếu tiền. Hãy kiểm tra trong Tài khoản và model.",
  ],
  budget_question: [
    "The question reached its token limit. Ask a shorter question.",
    "Câu hỏi đã chạm hạn mức token. Hãy hỏi ngắn hơn.",
  ],
  budget_day: [
    "The chat daily budget is exhausted. Try again tomorrow.",
    "Đã hết quỹ chat hôm nay. Hãy thử lại ngày mai.",
  ],
  budget_system: [
    "The shared daily budget is exhausted. Check Manager or try tomorrow.",
    "Đã hết quỹ chung hôm nay. Hãy kiểm tra Manager hoặc thử ngày mai.",
  ],
  provider_unclear: [
    "The provider result is uncertain. Usage is still being checked.",
    "Chưa rõ kết quả từ nhà cung cấp. Mức sử dụng vẫn đang được kiểm tra.",
  ],
  provider_refused: [
    "The provider refused the request. Check Manager and try again.",
    "Nhà cung cấp từ chối yêu cầu. Hãy kiểm tra Manager và thử lại.",
  ],
  bad_answer: [
    "The answer could not be validated. Try again.",
    "Không kiểm tra được câu trả lời. Hãy thử lại.",
  ],
  too_large: ["The question is too large. Ask a shorter question.", "Câu hỏi quá lớn. Hãy hỏi ngắn hơn."],
  source_withdrawn: [
    "A source is no longer available. Check access and ask again.",
    "Một nguồn không còn khả dụng. Hãy kiểm tra quyền và hỏi lại.",
  ],
  expired: ["The question expired. Ask again.", "Câu hỏi đã hết hạn. Hãy hỏi lại."],
  worker_lost: ["The worker stopped unexpectedly. Ask again.", "Worker đã dừng bất ngờ. Hãy hỏi lại."],
  internal_error: [
    "An internal error occurred. Check Manager and try again.",
    "Có lỗi nội bộ. Hãy kiểm tra Manager và thử lại.",
  ],
};
export function reasonMessage(reason: string | null, locale: "en" | "vi") {
  return (reason && reasons[reason]?.[locale === "en" ? 0 : 1]) || messages[locale].failed;
}
