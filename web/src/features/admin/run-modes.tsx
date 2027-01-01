"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useWritable } from "@/components/async-state";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { useLocale } from "@/lib/i18n/provider";
import type { SettingKey, SettingWrite, SettingsView } from "@/lib/studio-client";
import { useStudio } from "@/lib/studio-provider";
import { BootstrapTokenPanel } from "@/features/repositories/bootstrap-token-panel";

type Mode = { key: SettingKey };
const modes: Mode[] = [
  { key: "execution" },
  { key: "github" },
  { key: "dependencies" },
  { key: "bootstrap" },
  { key: "merge" },
];
const modeNames: Record<"execution" | "github" | "dependencies" | "bootstrap" | "merge", [string, string]> = {
  execution: ["Chạy model", "Run models"],
  github: ["GitHub", "GitHub"],
  dependencies: ["Cài thư viện", "Install packages"],
  bootstrap: ["Tạo repository", "Create repositories"],
  merge: ["Merge", "Merge"],
};
export const runModeCodeMessages: Record<string, [string, string]> = {
  real_execution_confirmation_required: [
    "Hãy xác nhận rủi ro và chi phí trước khi bật chạy thật.",
    "Confirm the risks and costs before enabling real execution.",
  ],
  cli_not_ready: [
    "Chưa có CLI được chứng nhận và bật. Hãy kiểm tra ở CLI và tài khoản.",
    "No certified, enabled CLI is ready. Check CLI & accounts.",
  ],
  account_not_usable: [
    "Chưa có tài khoản dùng được. Hãy đăng nhập hoặc bật tài khoản.",
    "No usable account is available. Sign in or enable an account.",
  ],
  repository_token_missing: [
    "Chưa có token repository đã kiểm.",
    "No checked repository token is available.",
  ],
  bootstrap_requires_real_github: ["Hãy bật GitHub thật trước.", "Enable real GitHub first."],
  creation_token_missing: [
    "Chưa có token tạo repository. Hãy nhập token bên dưới.",
    "No repository creation token is available. Add one below.",
  ],
  merge_requires_real_github: ["Hãy bật GitHub thật trước.", "Enable real GitHub first."],
  restore_not_rehearsed: ["Chưa ghi nhận diễn tập khôi phục.", "No restore rehearsal has been recorded."],
  stored_settings_invalid: [
    "Cài đặt cũ không hợp lệ. Hãy tải lại trang.",
    "Stored settings are invalid. Reload the page.",
  ],
  idempotency_conflict: [
    "Khóa lệnh đã được dùng cho thay đổi khác.",
    "This command key was used for a different change.",
  ],
  stale_revision: [
    "Cài đặt vừa được đổi ở nơi khác. Hãy tải lại rồi thử.",
    "Settings changed elsewhere. Reload and try again.",
  ],
  precondition_required: [
    "Phiên bản cài đặt đã cũ. Hãy tải lại rồi thử.",
    "The settings version is old. Reload and try again.",
  ],
  invalid_setting: ["Giá trị cài đặt không hợp lệ.", "The setting value is invalid."],
  response_lost: [
    "Chưa rõ kết quả. Hãy kiểm tra lại bằng cùng khóa lệnh.",
    "Result unknown. Check again using the same command key.",
  ],
  execution_requires_real_github: [
    "Chạy model không phụ thuộc GitHub. Hãy tải lại cài đặt.",
    "Model execution does not depend on GitHub. Reload settings.",
  ],
  owner_only: ["Chỉ chủ sở hữu có thể đổi cài đặt này.", "Only the owner can change this setting."],
  unauthorized: ["Phiên đăng nhập đã hết. Hãy đăng nhập lại.", "Your session ended. Sign in again."],
  invalid_idempotency_key: ["Khóa lệnh không hợp lệ. Hãy thử lại.", "The command key is invalid. Try again."],
  not_found: ["Không tìm thấy cài đặt.", "Setting not found."],
  offline: ["Mất kết nối. Kết nối lại để thay đổi.", "Disconnected. Reconnect to make changes."],
  not_configured: [
    "Thiết lập này chưa được cấu hình trên máy.",
    "This setting is not configured on this installation.",
  ],
  locked_by_version: [
    "Cài đặt bị khóa theo phiên bản hiện tại.",
    "This setting is locked by the current version.",
  ],
  read_only: ["Cài đặt này chỉ đọc.", "This setting is read only."],
  forbidden: ["Bạn không có quyền thay đổi cài đặt.", "You do not have permission to change settings."],
};
const shown = (key: SettingKey, value: unknown, vi: boolean) => {
  if (key === "execution" || key === "github")
    return value === "simulated" ? (vi ? "Mô phỏng" : "Simulated") : vi ? "Thật · bật" : "Real · on";
  return value === "on" ? (vi ? "Bật" : "On") : vi ? "Tắt" : "Off";
};
const enabledValue = (key: SettingKey, value: unknown) =>
  key === "execution" ? value !== "simulated" : key === "github" ? value !== "simulated" : value === "on";

export function RunModes() {
  const { client } = useStudio();
  const { locale } = useLocale();
  const writable = useWritable();
  const vi = locale === "vi";
  const [data, setData] = useState<SettingsView | null>(null);
  const [failed, setFailed] = useState(false);
  const [realConfirmed, setRealConfirmed] = useState(false);
  const [target, setTarget] = useState<Mode | null>(null);
  const [intent, setIntent] = useState<{ shown: unknown; wanted: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<{ text: string; bad?: boolean } | null>(null);
  const [unknown, setUnknown] = useState(false);
  const [online, setOnline] = useState(true);
  const pending = useRef<SettingWrite | null>(null);
  const load = useCallback(async () => {
    if (!client) return;
    try {
      setData(await client.settings());
      setFailed(false);
    } catch {
      setFailed(true);
    }
  }, [client]);
  useEffect(() => {
    void Promise.resolve().then(load);
  }, [load]);
  useEffect(() => {
    const update = () => setOnline(navigator.onLine);
    update();
    window.addEventListener("online", update);
    window.addEventListener("offline", update);
    return () => {
      window.removeEventListener("online", update);
      window.removeEventListener("offline", update);
    };
  }, []);

  function need(mode: Mode, view: SettingsView) {
    const requirements = view.settingDetails?.[mode.key]?.requirements ?? [];
    const unmet = requirements
      .filter((item) => !item.met)
      .map((item) => runModeCodeMessages[item.code]?.[vi ? 0 : 1] ?? item.code);
    if (mode.key === "execution" && !requirements.length && !view.claudeConfigured && !view.codexConfigured)
      unmet.push(vi ? "Chưa có CLI nào được bật" : "No CLI is enabled");
    return unmet;
  }
  async function send(retry = false) {
    const mode = target ?? modes.find((item) => item.key === pending.current?.key) ?? null;
    if (!client || !mode || busy || (!retry && !target)) return;
    setBusy(true);
    setNotice(null);
    try {
      if (!retry || !pending.current) {
        const value = await client.setting(mode.key);
        if (value.value !== intent?.shown) {
          setUnknown(false);
          pending.current = null;
          setTarget(null);
          setIntent(null);
          setNotice({ text: runModeCodeMessages.stale_revision[vi ? 0 : 1], bad: true });
          await load();
          return;
        }
        pending.current = {
          key: mode.key,
          realExecutionConfirmed: mode.key === "execution" && intent.wanted === "claude" && realConfirmed,
          value: intent.wanted,
          revision: value.revision,
          etag: value.etag,
          idempotencyKey: crypto.randomUUID(),
        };
      }
      const result = await client.changeSetting(pending.current);
      if (result.kind === "recorded") {
        setUnknown(false);
        pending.current = null;
        setTarget(null);
        setIntent(null);
        setNotice({ text: vi ? "Đã lưu thay đổi." : "Change saved." });
        await load();
      } else if (result.kind === "pending") {
        setUnknown(false);
        pending.current = null;
        setTarget(null);
        setIntent(null);
        setNotice({
          text: vi
            ? "Đã lưu thay đổi; đang chờ dịch vụ nhận cấu hình."
            : "Change saved; waiting for services to receive the configuration.",
        });
        await load();
      } else {
        setUnknown(false);
        const code =
          result.kind === "conflict"
            ? result.code
            : result.kind === "blocked"
              ? result.reasons[0]
              : result.kind;
        setNotice({
          text:
            runModeCodeMessages[code]?.[vi ? 0 : 1] ??
            (vi
              ? "Không thể lưu thay đổi. Hãy tải lại rồi thử."
              : "Could not save the change. Reload and try again."),
          bad: true,
        });
        pending.current = null;
        setTarget(null);
        setIntent(null);
        await load();
      }
    } catch (error) {
      const code = error instanceof Error ? error.message : "response_lost";
      setUnknown(code === "response_lost");
      setNotice({
        text: runModeCodeMessages[code]?.[vi ? 0 : 1] ?? runModeCodeMessages.response_lost![vi ? 0 : 1],
        bad: true,
      });
      setTarget(null);
      if (code !== "response_lost") {
        pending.current = null;
        setIntent(null);
        await load();
      }
    } finally {
      setBusy(false);
    }
  }
  const status = (mode: Mode, view: SettingsView) => {
    const applied = view.settingDetails?.[mode.key]?.applied ?? [];
    return (
      applied
        .map(
          (item) =>
            `${item.service === "api" ? "API" : item.service === "worker" ? "Worker" : "Preview"}: ${item.current ? (vi ? "đã nhận" : "acknowledged") : vi ? "đang chờ" : "waiting"}`,
        )
        .join(" · ") || (vi ? "Chưa có xác nhận dịch vụ" : "No service receipt")
    );
  };
  const nextValue = (mode: Mode, current: unknown) => {
    return enabledValue(mode.key, current)
      ? mode.key === "execution" || mode.key === "github"
        ? "simulated"
        : "off"
      : mode.key === "execution"
        ? "claude"
        : mode.key === "github"
          ? "real"
          : "on";
  };
  const modeName = (mode: Mode) => modeNames[mode.key as keyof typeof modeNames][vi ? 0 : 1];
  const open = (mode: Mode, value: unknown) => {
    setRealConfirmed(false);
    setIntent({ shown: value, wanted: nextValue(mode, value) });
    setTarget(mode);
  };
  return (
    <section className="space-y-4" aria-labelledby="run-modes-title">
      <header className="space-y-1">
        <h2 id="run-modes-title" className="text-lg font-semibold">
          {vi ? "Những gì thực sự chạy" : "What really runs"}
        </h2>
        <p className="text-sm text-muted-foreground">
          {vi
            ? "Đổi tại đây, không sửa file hay tự khởi động lại."
            : "Change here without editing files or restarting manually."}
        </p>
      </header>
      {failed && (
        <p role="alert" className="text-sm text-danger">
          {vi ? "Không tải được. Hãy thử lại." : "Could not load data. Try again."}{" "}
          <Button variant="link" onClick={() => void load()}>
            {vi ? "Thử lại" : "Try again"}
          </Button>
        </p>
      )}
      {data && (
        <>
          <p className="text-sm">
            {vi ? "Hiện tại: model" : "Currently: models"}{" "}
            {shown("execution", data.settingDetails?.execution?.value ?? data.execution, vi)}; GitHub{" "}
            {shown("github", data.settingDetails?.github?.value ?? data.github, vi)}.{" "}
            {vi
              ? "Các hàng bên dưới cho biết trạng thái còn lại."
              : "The rows below show the remaining states."}
          </p>
          <div className="hidden gap-3 px-4 text-xs text-muted-foreground lg:grid lg:grid-cols-[minmax(0,1.5fr)_minmax(110px,.6fr)_minmax(0,1fr)_minmax(120px,.7fr)_auto]">
            <span>{vi ? "Chức năng" : "Function"}</span>
            <span>{vi ? "Hiện tại" : "Now"}</span>
            <span>{vi ? "Cần trước" : "Needs first"}</span>
            <span>{vi ? "Dịch vụ đọc" : "Read by"}</span>
            <span>{vi ? "Thay đổi" : "Change"}</span>
          </div>
          <div className="space-y-3">
            {modes.map((mode) => {
              const detail = data.settingDetails?.[mode.key];
              const value =
                detail?.value ??
                (mode.key === "execution"
                  ? data.execution
                  : mode.key === "github"
                    ? data.github
                    : mode.key === "merge"
                      ? data.merge
                        ? "on"
                        : "off"
                      : mode.key === "bootstrap"
                        ? data.bootstrap
                          ? "on"
                          : "off"
                        : data.dependencies
                          ? "on"
                          : "off");
              const prerequisites = need(mode, data);
              const turningOff = enabledValue(mode.key, value);
              const blocked =
                unknown ||
                !writable ||
                !online ||
                !detail?.changeable ||
                (!turningOff && prerequisites.length > 0);
              const blockedReason = !online
                ? vi
                  ? "Mất kết nối."
                  : "No connection."
                : !writable
                  ? vi
                    ? "Bạn không có quyền thay đổi."
                    : "You do not have permission to make changes."
                  : detail?.reason
                    ? (runModeCodeMessages[detail.reason]?.[vi ? 0 : 1] ?? detail.reason)
                    : prerequisites[0];
              const action = turningOff
                ? vi
                  ? "Tắt"
                  : "Turn off"
                : mode.key === "execution" || mode.key === "github"
                  ? vi
                    ? "Bật thật"
                    : "Enable real"
                  : vi
                    ? "Bật"
                    : "Enable";
              return (
                <div key={mode.key} className="space-y-3">
                  <article className="grid min-w-0 gap-3 rounded-lg border border-border bg-card p-4 lg:grid-cols-[minmax(0,1.5fr)_minmax(110px,.6fr)_minmax(0,1fr)_minmax(120px,.7fr)_auto]">
                    <div className="min-w-0">
                      <h3 className="font-medium">{modeName(mode)}</h3>
                    </div>
                    <div>
                      <p className="text-xs text-muted-foreground">{vi ? "Hiện tại" : "Now"}</p>
                      <Badge>{shown(mode.key, value, vi)}</Badge>
                    </div>
                    <div className="min-w-0">
                      <p className="text-xs text-muted-foreground">{vi ? "Cần trước" : "Needs first"}</p>
                      {prerequisites.length ? (
                        <ul className="list-disc pl-4 text-sm">
                          {prerequisites.map((item) => (
                            <li key={item}>{item}</li>
                          ))}
                        </ul>
                      ) : (
                        <p className="text-sm">
                          {vi ? "Không có điều kiện bổ sung" : "No additional prerequisite"}
                        </p>
                      )}
                      {(mode.key === "execution" ||
                        mode.key === "github" ||
                        mode.key === "merge" ||
                        mode.key === "bootstrap") && (
                        <Link
                          className="text-link underline"
                          href={
                            mode.key === "execution"
                              ? "/workspace/runtime"
                              : mode.key === "github"
                                ? "/workspace/repositories"
                                : mode.key === "bootstrap"
                                  ? "#repository-creation-token"
                                  : "/admin/system"
                          }
                        >
                          {vi
                            ? mode.key === "execution"
                              ? "Đến CLI và tài khoản"
                              : mode.key === "github"
                                ? "Quản lý token repo"
                                : mode.key === "bootstrap"
                                  ? "Quản lý token tạo repository"
                                  : "Sang cài đặt liên quan"
                            : mode.key === "execution"
                              ? "Go to CLI & accounts"
                              : mode.key === "github"
                                ? "Manage repository token"
                                : mode.key === "bootstrap"
                                  ? "Manage repository creation token"
                                  : mode.key === "merge"
                                    ? "Go to backups"
                                    : "Manage repository token"}
                        </Link>
                      )}
                    </div>
                    <div className="min-w-0">
                      <p className="text-xs text-muted-foreground">{vi ? "Dịch vụ đọc" : "Read by"}</p>
                      <p className="break-words text-sm">
                        {data.settingDetails?.[mode.key]?.applied?.length
                          ? status(mode, data)
                          : vi
                            ? "API: chưa ghi nhận · Worker: chưa ghi nhận"
                            : "API: no receipt · Worker: no receipt"}
                      </p>
                    </div>
                    <div>
                      <Button
                        variant="outline"
                        disabled={blocked || busy || failed}
                        onClick={() => open(mode, value)}
                      >
                        {action}
                      </Button>
                      {unknown && (
                        <p className="mt-1 max-w-48 text-xs text-muted-foreground">
                          {runModeCodeMessages.response_lost[vi ? 0 : 1]}
                        </p>
                      )}
                      {(!writable || !online) && (
                        <p className="mt-1 max-w-40 text-xs text-muted-foreground">
                          {!online
                            ? vi
                              ? "Mất kết nối"
                              : "Disconnected"
                            : vi
                              ? "Chỉ xem · không có quyền ghi"
                              : "Read only · no write access"}
                        </p>
                      )}
                      {writable && online && detail && !detail.changeable && blockedReason && (
                        <p className="mt-1 max-w-48 text-xs text-muted-foreground">{blockedReason}</p>
                      )}
                    </div>
                  </article>
                  {client && mode.key === "bootstrap" && (
                    <BootstrapTokenPanel client={client} locale={locale} onChanged={load} />
                  )}
                </div>
              );
            })}
          </div>
        </>
      )}
      {data && (
        <section className="rounded-lg border border-border bg-card p-4">
          <h3 className="font-medium">{vi ? "Thay đổi gần đây" : "Recent changes"}</h3>
          <ul className="mt-2 space-y-2">
            {modes
              .flatMap((mode) =>
                (data.settingDetails?.[mode.key]?.changes ?? []).map((change, index) => ({
                  mode,
                  change,
                  index,
                })),
              )
              .sort((a, b) => new Date(b.change.when).getTime() - new Date(a.change.when).getTime())
              .map(({ mode, change, index }) => (
                <li key={`${mode.key}-${index}`} className="flex flex-wrap gap-x-3 text-sm">
                  <time>
                    {new Intl.DateTimeFormat(locale, { dateStyle: "medium", timeStyle: "short" }).format(
                      new Date(change.when),
                    )}
                  </time>
                  <span>
                    {modeName(mode)}: {shown(mode.key, change.fromValue, vi)} →{" "}
                    {shown(mode.key, change.toValue, vi)}
                  </span>
                </li>
              ))}
          </ul>
          {modes.every((mode) => !data.settingDetails?.[mode.key]?.changes?.length) && (
            <p className="mt-2 text-sm text-muted-foreground">{vi ? "Chưa có số liệu" : "No data"}</p>
          )}
        </section>
      )}
      {notice && (
        <p role={notice.bad ? "alert" : "status"} className="text-sm">
          {notice.text}
        </p>
      )}
      <Dialog
        open={target !== null}
        onOpenChange={(open) => {
          if (!open && !busy) {
            setTarget(null);
            setIntent(null);
          }
        }}
      >
        <DialogContent>
          <DialogTitle>
            {vi
              ? `Xác nhận ${target ? modeName(target) : "thay đổi"}`
              : `Confirm ${target ? modeName(target) : "change"}`}
          </DialogTitle>
          <DialogDescription className="mt-3">
            {target && (
              <>
                {vi ? "Thay đổi từ " : "Change from "}
                <strong>{shown(target.key, intent?.shown, vi)}</strong>
                {vi ? " sang " : " to "}
                <strong>
                  {intent ? shown(target.key, intent.wanted, vi) : vi ? "chưa có số liệu" : "No data"}
                </strong>
                .{" "}
                {target.key === "execution"
                  ? vi
                    ? "YuCrew điều khiển Docker trên máy này. Agent chạy lệnh thật trong container. Nhà cung cấp model tính phí trực tiếp cho bạn."
                    : "YuCrew controls Docker on this machine. Agents run real commands in containers. Your model provider charges you directly."
                  : target.key === "github"
                    ? vi
                      ? "Có thể tạo pull request nháp và thay đổi nhánh từ xa."
                      : "This can create draft pull requests and change remote branches."
                    : target.key === "dependencies"
                      ? vi
                        ? "Máy có thể tải và chạy mã từ gói phụ thuộc."
                        : "The machine may download and run dependency code."
                      : target.key === "bootstrap"
                        ? vi
                          ? "Có thể tạo repository trên GitHub bằng token đã lưu."
                          : "Repositories may be created on GitHub using the saved token."
                        : vi
                          ? "Pull request đã duyệt có thể được merge thật."
                          : "Approved pull requests can actually be merged."}{" "}
                {vi
                  ? "Có thể đổi lại tại hàng này; thay đổi bên ngoài không tự hoàn tác."
                  : "You can change it back here; external changes are not automatically undone."}
              </>
            )}
          </DialogDescription>
          {target?.key === "execution" && intent?.wanted === "claude" && (
            <label className="mt-4 flex gap-2">
              <Checkbox
                checked={realConfirmed}
                onChange={(event) => setRealConfirmed(event.target.checked)}
              />
              {vi
                ? "Tôi hiểu và đồng ý với các rủi ro và chi phí này."
                : "I understand and accept these risks and costs."}
            </label>
          )}
          <div className="mt-5 flex gap-2">
            <Button
              disabled={
                busy ||
                !writable ||
                unknown ||
                (target?.key === "execution" && intent?.wanted === "claude" && !realConfirmed)
              }
              onClick={() => void send()}
            >
              {target
                ? enabledValue(target.key, intent?.shown)
                  ? vi
                    ? `Tắt ${modeName(target)}`
                    : `Turn off ${modeName(target)}`
                  : vi
                    ? `Bật ${target.key === "execution" || target.key === "github" ? "thật " : ""}${modeName(target)}`
                    : `${target.key === "execution" || target.key === "github" ? "Enable real " : "Enable "}${modeName(target)}`
                : vi
                  ? "Xác nhận"
                  : "Confirm"}
            </Button>
            <Button
              variant="outline"
              disabled={busy}
              onClick={() => {
                pending.current = null;
                setTarget(null);
                setIntent(null);
              }}
            >
              {vi ? "Hủy" : "Cancel"}
            </Button>
          </div>
          {busy && (
            <p role="status" className="mt-3 text-sm">
              {vi
                ? "Đang lưu thay đổi; dịch vụ đang nhận cấu hình…"
                : "Saving change; services are receiving the configuration…"}
            </p>
          )}
        </DialogContent>
      </Dialog>
      {unknown && (
        <Button variant="outline" disabled={busy || !writable} onClick={() => void send(true)}>
          {vi ? "Kiểm tra lại bằng cùng khóa" : "Check again with the same key"}
        </Button>
      )}
      {busy && (
        <p role="status" className="text-sm">
          {vi ? "Đang lưu thay đổi…" : "Saving change…"}
        </p>
      )}
    </section>
  );
}
