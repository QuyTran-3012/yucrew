import type { components } from "../generated/api";

// Gói mà plan đã duyệt chọn nhưng Library chưa có kiến thức. Khớp GET /api/v1/library/outside.
export type OutsidePackage = components["schemas"]["OutsidePackage"];
export type OutsidePackagesView = components["schemas"]["OutsidePackagesView"];
export type OutsideChange = Pick<OutsidePackage, "ecosystem" | "name" | "revision" | "etag"> & {
  key: string;
};
/** Trang đổi số gói còn chờ thì menu đọc lại số. */
export const outsideChanged = "aegisflow:library-outside";
