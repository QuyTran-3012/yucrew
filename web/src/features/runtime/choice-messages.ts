export const en = {
  next: "Next try",
  add: "Add account",
  cancel: "Cancel",
  claude: "Claude",
  claudeDesc: "Sign in with a Claude plan: open the page, then paste the code here.",
  chatgpt: "Codex",
  chatgptDesc: "Sign in with a ChatGPT plan: in the browser or with a device code.",
  key: "API key",
  keyDesc: "Pay per token. Works with Anthropic, OpenAI or your own address.",
  resume: "Return to the current sign-in",
  checking: "Checking for an open sign-in…",
  failed: "Could not check for an open sign-in. Try again.",
  retry: "Retry",
  worker: "No worker is running",
  workerDetail: "Start the worker to add, check or change accounts.",
  allOut: "No account has quota left",
  allDetail: "Everything waits and starts again by itself.",
  strongMissing: "No account may use the strong model",
  strongDetail:
    "Planner, Tester, UI designer and Reviewer cannot start. YuCrew does not drop to a lighter model by itself. Add an account or turn the strong model on.",
  empty: "No accounts yet",
  emptyDetail: "Add a Claude or Codex account so stages can run.",
  cliOut: (name: string) => `Every ${name} account is out of quota`,
  cliDetail: (name: string) =>
    `Stages already running on ${name} wait. New stages may start on the other CLI.`,
} as const;
export const vi: {
  [K in keyof typeof en]: (typeof en)[K] extends (...args: never[]) => string
    ? (name: string) => string
    : string;
} = {
  next: "Lần thử kế",
  add: "Thêm tài khoản",
  cancel: "Hủy",
  claude: "Claude",
  claudeDesc: "Đăng nhập bằng gói Claude: mở trang rồi dán mã vào đây.",
  chatgpt: "Codex",
  chatgptDesc: "Đăng nhập bằng gói ChatGPT: qua trình duyệt hoặc mã thiết bị.",
  key: "API key",
  keyDesc: "Trả theo token. Dùng được với Anthropic, OpenAI hoặc địa chỉ riêng.",
  resume: "Quay lại phiên đăng nhập hiện tại",
  checking: "Đang kiểm tra phiên đăng nhập…",
  failed: "Không kiểm tra được phiên đăng nhập. Hãy thử lại.",
  retry: "Thử lại",
  worker: "Không có worker đang chạy",
  workerDetail: "Bật worker để thêm, kiểm tra hoặc đổi tài khoản.",
  allOut: "Không tài khoản nào còn quota",
  allDetail: "Mọi việc đang chờ và sẽ tự chạy lại.",
  strongMissing: "Không tài khoản nào dùng được model mạnh",
  strongDetail:
    "Lập plan, kiểm thử, thiết kế và rà soát chưa bắt đầu được. YuCrew không tự hạ xuống model nhẹ. Hãy thêm tài khoản hoặc bật model mạnh.",
  empty: "Chưa có tài khoản",
  emptyDetail: "Thêm một tài khoản Claude hoặc Codex để các stage chạy được.",
  cliOut: (name) => `Mọi tài khoản ${name} đều hết quota`,
  cliDetail: (name) => `Stage đang chạy bằng ${name} thì chờ. Stage mới có thể bắt đầu bằng CLI còn lại.`,
};

const roles: Record<string, { en: string; vi: string }> = {
  analyst: { en: "Analyst", vi: "Phân tích" },
  planner: { en: "Planner", vi: "Lập plan" },
  developer: { en: "Developer", vi: "Lập trình" },
  designer: { en: "UI designer", vi: "Thiết kế UI" },
  tester: { en: "Tester", vi: "Kiểm thử" },
  reviewer: { en: "Reviewer", vi: "Rà soát" },
};
export const roleName = (role: string, locale: "en" | "vi") => roles[role]?.[locale] ?? role;
