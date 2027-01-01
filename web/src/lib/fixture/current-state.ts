import type { NewRequest } from "../studio-client";
export const currentStateRequest: NewRequest = {
  title: "Ghi hiện trạng repository",
  description:
    "Ghi phần tài liệu hiện trạng còn thiếu tại docs/architecture/current-state.md và " +
    "docs/design-system.md. Giữ nguyên tài liệu tương đương đã có và dẫn tới chúng. " +
    "Mỗi nhận định dẫn file và dòng tại commit gốc theo [path:line@commit]. " +
    "Nếu cùng việc có nhiều cách làm, liệt kê các file và đề xuất một cách; không sửa mã. " +
    "Trần ghi do máy chủ đặt; kế hoạch không được nới quyền.",
  workflow: "small-change",
  touchesUi: false,
  touchesBackend: false,
  designChoice: "skip",
};
const equivalents = [
  [
    "docs/architecture/current-state.md",
    "docs/architecture/overview.md",
    "docs/architecture/readme.md",
    "docs/architecture.md",
    "docs/system-architecture.md",
    "architecture.md",
    "architecture/readme.md",
    "docs/technical-overview.md",
  ],
  [
    "docs/design-system.md",
    "docs/design-system/readme.md",
    "design-system.md",
    "design-system/readme.md",
    "docs/ui/design-system.md",
  ],
];
export function currentStateTargets(paths: string[]) {
  const write: string[] = [];
  const existing: string[] = [];
  for (const names of equivalents) {
    const match = paths.find((path) => names.includes(path.toLowerCase()));
    if (match) existing.push(match);
    else write.push(names[0]);
  }
  return { write, existing };
}
