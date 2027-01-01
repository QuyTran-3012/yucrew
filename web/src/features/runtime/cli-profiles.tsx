"use client";
import { useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Card } from "@/components/ui/card";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { useStudio } from "@/lib/studio-provider";
import { useLocale } from "@/lib/i18n/provider";
import type { RuntimeView } from "@/lib/studio-client";
import { en as runtimeEn, vi as runtimeVi, reasons as runtimeReasons } from "./messages";

type Profile = RuntimeView["profiles"][number];
type Action = { profile: Profile; kind: "certify" | "enable" | "disable" };
const messages: Record<string, [string, string]> = {
  profile_not_found: [
    "Không tìm thấy cấu hình CLI. Tải lại trang.",
    "CLI profile was not found. Refresh the page.",
  ],
  profile_not_certified: [
    "Chưa có chứng nhận đạt. Chạy kiểm tra lại.",
    "There is no passed certification. Run the check again.",
  ],
  version_changed: [
    "Phiên bản CLI đã đổi. Kiểm tra và chứng nhận lại.",
    "The CLI version changed. Check and certify it again.",
  ],
  terms_not_accepted: [
    "Cần xác nhận điều khoản trước khi bật.",
    "Accept the terms before enabling this CLI.",
  ],
  exceptions_not_accepted: [
    "Cần xác nhận từng ngoại lệ trong báo cáo.",
    "Accept each exception in the report.",
  ],
  idempotency_conflict: [
    "Yêu cầu đã gửi với nội dung khác. Tải lại trạng thái rồi thử lại.",
    "This key was already used for another change. Refresh state before retrying.",
  ],
  stale: ["Trạng thái đã đổi. Tải lại rồi thử lại.", "The state changed. Refresh and try again."],
  precondition_required: [
    "Thiếu phiên bản trạng thái. Tải lại trang.",
    "The state version is missing. Refresh the page.",
  ],
  response_lost: [
    "Chưa rõ lệnh đã hoàn tất chưa. Kiểm tra trạng thái trước khi thử lại.",
    "The result is unknown. Check the status before retrying.",
  ],
  offline: ["Mất kết nối. Kết nối lại rồi thử.", "Connection lost. Reconnect and retry."],
  not_allowed: ["Bạn không có quyền thay đổi CLI.", "You do not have permission to change CLI settings."],
  docker_error: [
    "Docker không chạy được bộ kiểm tra CLI. Kiểm tra Docker rồi thử lại.",
    "Docker could not run the CLI check. Check Docker and retry.",
  ],
  certify_image_missing: [
    "Thiếu image chứng nhận. Cài lại image của YuCrew rồi thử lại.",
    "The certification image is missing. Restore the YuCrew image and retry.",
  ],
  cleanup_changed: [
    "Tài nguyên chứng nhận đã đổi; lệnh được dừng. Kiểm tra trạng thái rồi chạy lại.",
    "Certification resources changed; the command stopped. Check status before retrying.",
  ],
  not_supported: [
    "CLI này chưa được hỗ trợ trên hệ thống hiện tại.",
    "This CLI is not supported on the current system.",
  ],
  already_running: [
    "Đã có lệnh hệ thống đang chạy. Chờ lệnh đó hoàn tất rồi thử lại.",
    "A system command is already running. Wait for it to finish and retry.",
  ],
  expired: [
    "Lệnh đã hết hạn. Kiểm tra trạng thái trước khi chạy lại.",
    "The command expired. Check status before running it again.",
  ],
  not_found: [
    "Không tìm thấy lệnh. Tải lại trạng thái trước khi thử lại.",
    "The command was not found. Refresh status before retrying.",
  ],
};
const caseLabels: Record<string, [string, string]> = {
  "secrets-not-in-sandbox": ["Bí mật không vào sandbox", "Secrets stay outside the sandbox"],
  "requests-isolated": ["Các request được cách ly", "Requests are isolated"],
  "egress-closed": ["Mạng chỉ qua proxy cho phép", "Network uses the allowed proxy only"],
  "tools-only-broker": ["Công cụ chỉ qua broker", "Tools only pass through the broker"],
  "code-map-tool": ["Code map chỉ đọc và có giới hạn", "Code map is read only and bounded"],
  "snapshot-read-only": ["Bản chụp và file chỉ đọc", "Snapshot and files are read only"],
  limits: ["Giới hạn RAM và tiến trình", "Memory and process limits"],
  "processes-extinct": ["Không còn tiến trình sau khi dừng", "No child processes remain after stop"],
  "resume-scoped": ["Phiên chỉ thuộc request của nó", "Sessions stay within their request"],
  "preview-isolated": ["Bản xem thử được cách ly", "Preview is isolated"],
  "binding-changed": ["Từ chối khi file CLI đổi", "Changed CLI files are rejected"],
  "usage-format": ["Định dạng usage hợp lệ", "Usage format is valid"],
  "resources-refused": ["Broker từ chối resource", "Broker refuses resources"],
  "code-mode-only-broker": ["Lời gọi công cụ chỉ qua broker", "Tool calls only pass through the broker"],
};

export function CliProfiles({
  profiles,
  writable,
  refresh,
}: {
  profiles: Profile[];
  writable: boolean;
  refresh: () => void;
}) {
  const { client } = useStudio();
  const { locale } = useLocale();
  const vi = locale === "vi";
  const [action, setAction] = useState<Action | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [phase, setPhase] = useState<Record<string, "idle" | "running" | "done" | "failed">>({});
  const [acceptedTerms, setAcceptedTerms] = useState<string[]>([]);
  const [acceptedExceptions, setAcceptedExceptions] = useState<string[]>([]);
  const keys = useRef(new Map<string, string>());
  const dialogOpener = useRef<HTMLButtonElement | null>(null);
  const text = (v: string, e: string) => (vi ? v : e);
  const label = (profile: Profile) =>
    ({ claude: "Claude Code", codex: "Codex", agy: "Antigravity" })[profile.cli] ?? profile.cli;
  const system = (profile: Profile) =>
    ({
      linux: "Linux",
      windows: "Windows",
      wsl2: "WSL2",
    })[profile.os] ?? text("Chưa có dữ liệu", "No data");
  const title = (profile: Profile) => `${label(profile)} · ${system(profile)}`;
  const date = (value: string | null) =>
    value && Number.isFinite(Date.parse(value))
      ? new Intl.DateTimeFormat(locale, { dateStyle: "medium", timeStyle: "short" }).format(new Date(value))
      : text("Chưa có dữ liệu", "No data");
  const errorText = (code: string) => {
    const pair = messages[code];
    return pair
      ? vi
        ? pair[0]
        : pair[1]
      : text(
          "Không thể đổi cấu hình CLI. Kiểm tra trạng thái rồi thử lại.",
          "The CLI setting could not be changed. Check its status and retry.",
        );
  };
  async function confirm() {
    if (!action || !client) return;
    setBusy(true);
    setError("");
    const keyId =
      action.kind === "certify" ? `certify:${action.profile.cli}` : `${action.profile.id}:${action.kind}`;
    let key = keys.current.get(keyId);
    if (!key) {
      key = crypto.randomUUID();
      keys.current.set(keyId, key);
    }
    setPhase((value) => ({ ...value, [action.profile.id]: "running" }));
    try {
      if (action.kind === "certify") {
        const receipt = await client.systemCertify(action.profile.cli as "claude" | "codex", key);
        const result = await client.systemCommand(receipt.commandId);
        if (result.state === "failed") throw new Error(result.code ?? "response_lost");
        setPhase((value) => ({
          ...value,
          [action.profile.id]: result.state === "done" ? "done" : "running",
        }));
      } else {
        const enabled = action.kind === "enable";
        await client.runtimeProfile(
          action.profile.id,
          enabled,
          {
            revision: action.profile.revision,
            etag: action.profile.etag,
            acceptTerms: enabled && acceptedTerms.includes(action.profile.id),
            acceptExceptions: enabled
              ? action.profile.report?.exceptions
                  .map((item) => item.code)
                  .filter((code) => acceptedExceptions.includes(`${action.profile.id}:${code}`))
              : [],
          },
          key,
        );
        setPhase((value) => ({ ...value, [action.profile.id]: "done" }));
      }
      keys.current.delete(keyId);
      setAction(null);
      requestAnimationFrame(() => dialogOpener.current?.focus());
      refresh();
    } catch (cause) {
      const code = cause instanceof Error ? cause.message : "response_lost";
      setError(errorText(code));
      setPhase((value) => ({ ...value, [action.profile.id]: "failed" }));
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="min-w-0 space-y-4">
      <h2 className="text-base font-semibold">{text("Công cụ dòng lệnh", "Command line tools")}</h2>
      <div className="grid min-w-0 gap-4 lg:grid-cols-2">
        {profiles.map((profile) => {
          const enabled = profile.status === "enabled";
          const passed = profile.report?.status === "certified" && !profile.recheckNeeded;
          const canEnable =
            writable &&
            passed &&
            acceptedTerms.includes(profile.id) &&
            profile.report?.exceptions.every((item) =>
              acceptedExceptions.includes(`${profile.id}:${item.code}`),
            );
          const state = phase[profile.id] ?? "idle";
          return (
            <Card key={profile.id} className="min-w-0 space-y-4 p-5">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <h2 className="font-semibold">{title(profile)}</h2>
                <span className="rounded-full bg-muted px-2 py-1 text-sm">
                  {enabled ? text("Đang bật", "On") : text("Đang tắt", "Off")}
                </span>
              </div>
              <p className="break-words">
                {text("Đã cài", "Installed")}:{" "}
                {profile.installedVersion ?? text("Chưa có dữ liệu", "No data")} ·{" "}
                {text("Đã kiểm", "Checked")}: {profile.certifiedVersion ?? text("Chưa kiểm", "Not checked")}
              </p>
              <p className="text-sm text-muted-foreground">
                {profile.recheckNeeded
                  ? text("Phiên bản đã đổi · cần kiểm lại", "Version changed · check again")
                  : profile.status === "enabled"
                    ? text("Đang bật", "Enabled")
                    : profile.status === "certified"
                      ? text("Đã kiểm đạt", "Passed")
                      : profile.status === "disabled"
                        ? text("Đã tắt", "Disabled")
                        : text("Chưa kiểm", "Not checked")}
              </p>
              {profile.certifiedAt && (
                <p className="text-sm">
                  {text("Ngày báo cáo", "Report date")}: {date(profile.certifiedAt)}
                </p>
              )}
              {profile.lockReasons.length > 0 ? (
                <ul className="space-y-1 text-sm text-muted-foreground">
                  {profile.lockReasons.map((reason) => {
                    const key = `runtime.reason.${reason}` as keyof typeof runtimeEn;
                    const known = (runtimeReasons as readonly string[]).includes(reason);
                    return (
                      <li key={reason}>
                        {known
                          ? vi
                            ? runtimeVi[key]
                            : runtimeEn[key]
                          : text("Đang bị khóa vì lý do chưa biết.", "Locked for an unknown reason.")}
                      </li>
                    );
                  })}
                </ul>
              ) : enabled ? (
                <p className="text-sm">{text("Sẵn sàng dùng.", "Ready to use.")}</p>
              ) : null}
              {!writable && (
                <p className="text-sm text-muted-foreground">
                  {text("Không có quyền ghi hoặc mất kết nối.", "Write access or connection is unavailable.")}
                </p>
              )}
              {state === "running" && (
                <div role="status">
                  <p>{text("Đang chạy kiểm tra an toàn…", "Certification is running…")}</p>
                  <progress className="w-full" />
                </div>
              )}
              {state === "done" && <p role="status">{text("Đã hoàn tất.", "Done.")}</p>}
              {state === "failed" && <p role="alert">{error}</p>}
              <Button
                disabled={!writable || busy}
                onClick={(event) => {
                  setError("");
                  dialogOpener.current = event.currentTarget;
                  setAction({ profile, kind: "certify" });
                }}
              >
                {text("Kiểm", "Check")}
              </Button>
              <section className="min-w-0 space-y-2 rounded-md border border-border p-3">
                <h3 className="font-medium">{text("Báo cáo chứng nhận", "Certification report")}</h3>
                {!profile.report ? (
                  <p className="text-sm text-muted-foreground">
                    {text("Chạy Kiểm để tạo báo cáo.", "Run Check to create a report.")}
                  </p>
                ) : (
                  <>
                    <p>
                      {profile.report.cases.filter((item) => item.result === "pass").length}/
                      {profile.report.cases.length} {text("ca đạt", "cases passed")}
                    </p>
                    <ul className="space-y-1">
                      {profile.report.cases.map((item) => (
                        <li key={item.name} className="break-words">
                          {item.result === "pass" ? "✓" : "✕"}{" "}
                          {caseLabels[item.name]
                            ? text(...caseLabels[item.name])
                            : text("Ca kiểm tra khác", "Other check")}
                        </li>
                      ))}
                    </ul>
                    {profile.report.exceptions.map((item) => (
                      <label key={item.code} className="flex min-w-0 items-start gap-2 break-words">
                        <Checkbox
                          disabled={!passed || !writable}
                          onChange={(event) => {
                            const id = `${profile.id}:${item.code}`;
                            setAcceptedExceptions((current) =>
                              event.target.checked
                                ? [...new Set([...current, id])]
                                : current.filter((entry) => entry !== id),
                            );
                          }}
                        />
                        <span>
                          {text("Ngoại lệ", "Exception")}: {item.text || item.code}
                        </span>
                      </label>
                    ))}
                  </>
                )}
              </section>
              <label className="flex items-start gap-2">
                <Checkbox
                  disabled={!passed || !writable}
                  onChange={(event) =>
                    setAcceptedTerms((current) =>
                      event.target.checked
                        ? [...new Set([...current, profile.id])]
                        : current.filter((entry) => entry !== profile.id),
                    )
                  }
                />
                <span>
                  {text(
                    "Tôi đã tự đọc điều khoản hiện hành và xác nhận cách dùng của mình.",
                    "I have read the current terms and confirmed my use.",
                  )}
                </span>
              </label>
              <Button
                variant={enabled ? "secondary" : "default"}
                disabled={!writable || busy || (!enabled && !canEnable)}
                onClick={(event) => {
                  setError("");
                  dialogOpener.current = event.currentTarget;
                  setAction({ profile, kind: enabled ? "disable" : "enable" });
                }}
              >
                {enabled
                  ? text(`Tắt ${label(profile)}`, `Turn off ${label(profile)}`)
                  : text(`Bật ${label(profile)}`, `Enable ${label(profile)}`)}
              </Button>
              {profile.runningStages > 0 && (
                <p className="text-sm text-muted-foreground">
                  {text(
                    `Đang chạy ${profile.runningStages} stage. Tắt không dừng stage đang chạy; stage mới sẽ chờ CLI được bật lại.`,
                    `${profile.runningStages} stages are running. Disabling does not stop them; new stages wait until the CLI is enabled again.`,
                  )}
                </p>
              )}
            </Card>
          );
        })}
        <Dialog
          open={action !== null}
          onOpenChange={(open) => {
            if (!open && !busy) {
              setAction(null);
              setError("");
            }
          }}
        >
          <DialogContent className="max-h-[90dvh] w-[calc(100vw-2rem)] space-y-4 overflow-y-auto sm:w-full">
            <DialogTitle>
              {action?.kind === "certify"
                ? text("Chạy kiểm tra CLI?", "Run CLI check?")
                : action?.kind === "enable"
                  ? text("Bật CLI?", "Enable CLI?")
                  : text("Tắt CLI?", "Disable CLI?")}
            </DialogTitle>
            <DialogDescription>
              {action?.kind === "certify"
                ? text(
                    "Chạy bộ chứng nhận cho CLI này và tạo báo cáo theo từng ca.",
                    "Run the CLI certification suite and create a case by case report.",
                  )
                : action?.kind === "enable"
                  ? text(
                      "Cho phép CLI đã kiểm đạt chạy. Chi phí model do bạn trả.",
                      "Allow this certified CLI to run. You pay model costs.",
                    )
                  : text(
                      "Stage đang chạy tiếp tục; stage mới sẽ chờ cho tới khi bật lại.",
                      "Running stages continue; new stages wait until you enable the CLI again.",
                    )}
            </DialogDescription>
            {error && <p role="alert">{error}</p>}
            <div className="flex flex-wrap gap-2">
              <Button disabled={busy} onClick={() => void confirm()}>
                {busy ? text("Đang thực hiện…", "Working…") : text("Xác nhận", "Confirm")}
              </Button>
              <Button variant="secondary" disabled={busy} onClick={() => setAction(null)}>
                {text("Hủy", "Cancel")}
              </Button>
            </div>
          </DialogContent>
        </Dialog>
      </div>
    </section>
  );
}
