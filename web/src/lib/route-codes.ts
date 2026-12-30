import type { StageRoute } from "@/lib/studio-client";

type RouteCode = NonNullable<StageRoute["reason"]>;
const labels: Record<RouteCode, { en: string; vi: string }> = {
  api_key_not_automatic: {
    en: "The subscription account is used first. Choose the API key in Assignments, or remove the subscription account.",
    vi: "Tài khoản thuê bao được ưu tiên. Chọn API key trong Phân công hoặc bỏ tài khoản thuê bao.",
  },
  assignment_without_cli: {
    en: "Add an account for the CLI this stage started with to Assignments.",
    vi: "Thêm tài khoản của CLI đã bắt đầu bước này vào Phân công.",
  },
  cli_not_allowed: { en: "CLI is not turned on", vi: "CLI chưa được bật" },
  cli_not_certified: { en: "CLI is not certified", vi: "CLI chưa được chứng nhận" },
  no_account: { en: "No account available", vi: "Không có tài khoản khả dụng" },
  account_disabled: { en: "Account is turned off", vi: "Tài khoản đã tắt" },
  needs_signin: { en: "Needs sign-in", vi: "Cần đăng nhập" },
  model_missing: { en: "Model is missing", vi: "Thiếu model" },
  model_not_allowed: { en: "This account may not use the model", vi: "Tài khoản này không được dùng model" },
  model_off: { en: "Model is turned off", vi: "Model đã tắt" },
  model_not_checked: { en: "Model not checked yet", vi: "Model chưa được kiểm tra" },
  account_changing: { en: "Account is changing", vi: "Tài khoản đang thay đổi" },
  quota: { en: "Out of quota", vi: "Hết quota" },
  busy: { en: "Busy with another run", vi: "Đang bận với lượt chạy khác" },
  rate_limited: { en: "Rate limited", vi: "Đang bị giới hạn tốc độ" },
  rate_limit: { en: "Rate limited", vi: "Đang bị giới hạn tốc độ" },
  already_tried: { en: "Already tried in this round", vi: "Đã thử trong đợt này" },
  approval_scope: {
    en: "The plan approval doesn't cover this CLI",
    vi: "Duyệt kế hoạch chưa bao gồm CLI này",
  },
  needs_approval: { en: "Needs plan approval", vi: "Cần duyệt kế hoạch" },
  route_chosen: { en: "Route chosen", vi: "Đã chọn đường chạy" },
  probe: { en: "Quota check", vi: "Kiểm tra quota" },
  earlier_unavailable: { en: "Earlier choice unavailable", vi: "Lựa chọn trước không khả dụng" },
  manager_stronger: { en: "Manager selected a stronger model", vi: "Manager đã chọn model mạnh hơn" },
  manager_other_cli: { en: "Manager selected another CLI", vi: "Manager đã chọn CLI khác" },
  manager_no_choice: {
    en: "No assigned choice meets the Manager request",
    vi: "Không còn lựa chọn được phân công phù hợp yêu cầu Manager",
  },
  rule_order: { en: "Selected by priority", vi: "Đã chọn theo thứ tự ưu tiên" },
};

type RouteMessages = { [K in RouteCode as `route.${K}`]: string };
function messages(locale: "en" | "vi"): RouteMessages {
  return Object.fromEntries(
    Object.entries(labels).map(([code, value]) => [`route.${code}`, value[locale]]),
  ) as RouteMessages;
}
export const en = messages("en");
export const vi = messages("vi");

export function routeReason(code: string, locale: "en" | "vi" = "en"): string {
  return Object.hasOwn(labels, code) ? labels[code as RouteCode][locale] : code;
}
