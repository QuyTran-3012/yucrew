import type { components } from "@/generated/api";
import type { Locale } from "@/lib/i18n/provider";
type Conditions = components["schemas"]["SkillPageConditionsView"];
export const messages = {
  en: {
    intro: "A skill is a guide for one kind of work. See which stages use skills and when.",
    stage: "By stage",
    stack: "By stack",
    project: "Show for project",
    all: "All projects",
    always: "Always",
    source: "Source",
    builtin: "Built in",
    root: "All of YuCrew",
    repository: "Repository of this project",
    available: "Available",
    unavailable: "Unavailable",
    on: "Will be used",
    off: "Not used",
    depends: "Depends",
    edit: "Edit",
    rules: "When rules conflict",
    precedence: "The left one wins.",
    order: ["Safety", "Repository rules", "Stack rules (Library)", "General rules"],
    unused: "Skills listed but not used",
    unusedWhy: "This stage runs as code, so no AI reads this skill.",
    noAi: "Stages that run without AI",
    empty: "No skill yet",
    conditional: "Depends on the request or files",
    precedenceMobile: "The upper one wins.",
    requestTypes: {
      api: "the request has an API part",
      db: "the request has a database part",
      ui: "the request has a user interface part",
    },
    fileSignal: "the project has the file",
    deps_any: "The project does not use a required package.",
    signals_any: "The required stack signal was not found.",
    replaced_by_repo: "The repository version takes precedence.",
    missing: "The skill is unavailable.",
    dependsWhy: "This depends on the request, files or project scan.",
    onWhy: "The project meets the known conditions.",
    unknown: "No data",
    and: " and ",
    or: " or ",
    packages: "the project uses",
    files: "the task includes files matching",
    request: "the request matches",
    signals: "the project has the signal",
    when: "When",
  },
  vi: {
    intro: "Skill là hướng dẫn làm một loại việc. Trang này cho biết stage nào dùng skill nào và khi nào.",
    stage: "Theo stage",
    stack: "Theo stack",
    project: "Xem cho project",
    all: "Mọi project",
    always: "Luôn bật",
    source: "Nguồn",
    builtin: "Có sẵn",
    root: "Toàn YuCrew",
    repository: "Repo của project",
    available: "Sẵn có",
    unavailable: "Không sẵn có",
    on: "Sẽ bật",
    off: "Không bật",
    depends: "Tùy điều kiện",
    edit: "Sửa",
    rules: "Khi các quy tắc mâu thuẫn",
    precedence: "Bên trái thắng bên phải.",
    order: ["An toàn", "Quy tắc của repo", "Quy tắc của stack (Library)", "Quy tắc chung"],
    unused: "Skill đang khai nhưng chưa dùng",
    unusedWhy: "Stage này chạy bằng code nên không có AI đọc skill.",
    noAi: "Các stage chạy không dùng AI",
    empty: "Chưa có skill",
    conditional: "Tùy yêu cầu hoặc file",
    precedenceMobile: "Bên trên thắng bên dưới.",
    requestTypes: {
      api: "yêu cầu có phần API",
      db: "yêu cầu có phần database",
      ui: "yêu cầu có phần giao diện",
    },
    fileSignal: "project có file",
    deps_any: "Project không dùng gói cần thiết.",
    signals_any: "Không tìm thấy tín hiệu stack cần thiết.",
    replaced_by_repo: "Phiên bản trong repo được ưu tiên.",
    missing: "Skill không sẵn có.",
    dependsWhy: "Tùy yêu cầu, file hoặc kết quả quét project.",
    onWhy: "Project thỏa các điều kiện đã biết.",
    unknown: "Chưa có số liệu",
    and: " và ",
    or: " hoặc ",
    packages: "project dùng",
    files: "task có file khớp",
    request: "yêu cầu khớp",
    signals: "project có tín hiệu",
    when: "Khi",
  },
} as const;
export function conditionSentence(c: Conditions, locale: Locale, formatFiles = false) {
  const m = messages[locale];
  const parts = (["packages", "files", "request", "signals"] as const)
    .filter((key) => c[key].length)
    .map((key) => {
      if (key === "request")
        return c.request
          .map((value) => m.requestTypes[value as keyof typeof m.requestTypes] ?? value)
          .join(m.or);
      if (key === "signals")
        return c.signals
          .map((value) => `${value.includes(".") ? m.fileSignal : m.signals} ${value}`)
          .join(m.or);
      return `${m[key]} ${c[key].map((value) => (key === "files" && formatFiles ? `\u0001${value}\u0001` : value)).join(m.or)}`;
    });
  return parts.length ? `${m.when} ${parts.join(m.and)}.` : `${m.always}.`;
}
