"use client";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { useWritable } from "@/components/async-state";
import { PageHeader } from "@/components/page-header";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Select, SelectField } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { CodeGraphSettings } from "./code-graph-settings";
import { RunModes } from "./run-modes";
import { DailyLimits } from "@/features/usage/daily-limits";
import { isApiError } from "@/lib/api/errors";
import { rememberDefaultLocale, useLocale } from "@/lib/i18n/provider";
import type { ManagerFixSetting, SettingKey, SettingsView } from "@/lib/studio-client";
import { useStudio } from "@/lib/studio-provider";

type Detail = NonNullable<SettingsView["settingDetails"]>[string];
type Change = { key: SettingKey; shown: Detail["value"]; next: string | number | ManagerFixSetting | null };

const editable: SettingKey[] = [
  "language",
  "timezone",
  "knowledge",
  "dependencies",
  "previews",
  "manager_fix",
  "code_map_prompt",
  "code_map_prompt_tokens",
];
const languages: Record<string, string> = { vi: "Tiếng Việt", en: "English" };
const sameValue = (a: Detail["value"], b: Detail["value"]) =>
  typeof a === "object" && a !== null && typeof b === "object" && b !== null
    ? a.enabled === b.enabled && a.perTask === b.perTask && a.perRequest === b.perRequest
    : a === b;

/** Trình duyệt có thể chỉ biết tên cũ (Asia/Saigon), nên luôn thêm giờ Việt Nam và giá trị đang dùng. */
function timezones(current: string) {
  return [...new Set([...Intl.supportedValuesOf("timeZone"), "Asia/Ho_Chi_Minh", "UTC", current])].sort();
}

export function Settings() {
  const { client, projectId } = useStudio();
  const { locale } = useLocale();
  const writable = useWritable();
  const vi = locale === "vi";
  const [data, setData] = useState<SettingsView | null>(null);
  const [error, setError] = useState<"owner" | "error" | null>(null);
  const [notice, setNotice] = useState<{ text: string; bad?: boolean } | null>(null);
  const [busy, setBusy] = useState(false);
  const [dialog, setDialog] = useState<"general" | "reset" | "manager" | "password" | "code-map" | null>(
    null,
  );
  const [passwordSetting, setPasswordSetting] = useState<Awaited<
    ReturnType<NonNullable<typeof client>["passwordLogin"]>
  > | null>(null);
  const [passwordLoadError, setPasswordLoadError] = useState(false);
  const [password, setPassword] = useState("");
  const [passwordError, setPasswordError] = useState<"wrong" | "throttled" | "error" | null>(null);
  const [language, setLanguage] = useState("");
  const [timezone, setTimezone] = useState("");
  const [mapTokens, setMapTokens] = useState(1500);
  const [perTask, setPerTask] = useState(3);
  const [perRequest, setPerRequest] = useState(10);

  const load = useCallback(
    () =>
      client?.settings().then(
        (value) => {
          setData(value);
          setError(null);
        },
        (reason: unknown) => setError(isApiError(reason, "owner_only") ? "owner" : "error"),
      ),
    [client],
  );
  useEffect(() => {
    void load();
  }, [load]);
  const loadPassword = useCallback(() => {
    void client?.passwordLogin().then(
      (value) => {
        setPasswordSetting(value);
        setPasswordLoadError(false);
      },
      () => setPasswordLoadError(true),
    );
  }, [client]);
  useEffect(() => {
    loadPassword();
  }, [loadPassword]);
  function closeDialog() {
    setPassword("");
    setPasswordError(null);
    setDialog(null);
  }
  async function savePassword(required: boolean) {
    if (!client || !passwordSetting || busy) return;
    setBusy(true);
    setPasswordError(null);
    try {
      await client.changePasswordLogin({
        required,
        revision: passwordSetting.revision,
        etag: passwordSetting.etag,
        idempotencyKey: crypto.randomUUID(),
        ...(required ? {} : { password }),
      });
      setPassword("");
      setDialog(null);
      loadPassword();
      setNotice({ text: vi ? "Đã lưu, có hiệu lực ngay." : "Saved, in effect now." });
    } catch (reason) {
      setPassword("");
      setPasswordError(
        isApiError(reason, "invalid_credentials")
          ? "wrong"
          : isApiError(reason, "login_throttled")
            ? "throttled"
            : "error",
      );
      if (required) loadPassword();
    } finally {
      setBusy(false);
    }
  }

  async function apply(changes: Change[]) {
    if (!client || busy || !changes.length) return;
    setBusy(true);
    setNotice(null);
    let text = changes.some(({ key }) => key === "code_map_prompt" || key === "code_map_prompt_tokens")
      ? vi
        ? "Đã lưu, áp dụng từ stage tiếp theo."
        : "Saved, applies from the next stage."
      : vi
        ? "Đã lưu, có hiệu lực ngay."
        : "Saved, in effect now.";
    let bad = false;
    try {
      for (const { key, shown, next } of changes) {
        const now = await client.setting(key);
        // Lần gửi trước có thể đã được ghi dù mất phản hồi.
        if (next === null ? now.source !== "owner" : now.source === "owner" && sameValue(now.value, next))
          continue;
        const result = sameValue(now.value, shown)
          ? await client.changeSetting({
              key,
              ...(next === null ? {} : { value: next }),
              revision: now.revision,
              etag: now.etag,
              idempotencyKey: crypto.randomUUID(),
            })
          : { kind: "stale" as const };
        if (result.kind === "recorded") continue;
        bad = true;
        text =
          result.kind === "stale"
            ? vi
              ? "Có người vừa đổi mục này. Xem lại giá trị mới rồi thử lại."
              : "Someone just changed this. Check the new value and try again."
            : vi
              ? "Không lưu được. Hãy thử lại."
              : "Could not save. Try again.";
        break;
      }
    } catch {
      bad = true;
      text = vi
        ? "Chưa rõ đã lưu hay chưa. Kiểm tra giá trị bên dưới rồi thử lại."
        : "It is not clear whether this was saved. Check the values below and try again.";
    }
    await load();
    if (changes.some(({ key }) => key === "language"))
      await client.defaultLanguage().then(rememberDefaultLocale, () => {});
    setNotice({ text, bad });
    setDialog(null);
    setBusy(false);
  }

  const detail = (key: string): Detail | undefined => data?.settingDetails?.[key];
  const change = (key: SettingKey, next: string | number | ManagerFixSetting | null): Change => ({
    key,
    shown: detail(key)?.value ?? null,
    next,
  });
  const names: Record<string, string> = {
    language: vi ? "Ngôn ngữ mặc định" : "Default language",
    timezone: vi ? "Múi giờ" : "Time zone",
    knowledge: vi ? "Đưa kiến thức vào prompt" : "Add knowledge to prompts",
    dependencies: vi ? "Cho cài thư viện" : "Install packages",
    previews: vi ? "Bản xem trước" : "Previews",
    manager_fix: vi ? "Manager tự xử lý lỗi" : "The Manager fixes errors on its own",
    code_map_prompt: vi ? "Đưa bản đồ vào prompt" : "Add code graph to prompts",
    code_map_prompt_tokens: vi ? "Giới hạn token của bản đồ" : "Code graph token limit",
  };
  const hints: Record<string, string> = {
    knowledge: vi
      ? "Stage nhận bài học và quy ước của dự án."
      : "Stages get the project's lessons and conventions.",
    dependencies: vi ? "Chỉ những gói có trong plan đã duyệt." : "Only the packages in the approved plan.",
    previews: vi ? "Mở thử web của từng yêu cầu." : "Open the web app of each request.",
  };
  const locked: Record<string, React.ReactNode> = {
    locked_by_version: (
      <>
        {vi ? "Phiên bản agent đang dùng đã tắt mục này. " : "The agent version in use has this turned off. "}
        <Link className="text-link underline" href="/workspace/agents">
          {vi ? "Duyệt phiên bản mới" : "Approve a new version"}
        </Link>
      </>
    ),
    not_configured: vi ? "Máy này chưa cài phần bản xem trước." : "Previews are not set up on this machine.",
  };
  const present = (value: boolean) => (
    <Badge>{value ? (vi ? "Đã có" : "Present") : vi ? "Chưa có" : "Missing"}</Badge>
  );
  const manager = detail("manager_fix")?.value;
  const fix = manager && typeof manager === "object" ? manager : null;
  const owned = editable.filter((key) => detail(key)?.source === "owner");
  const tools: [string, boolean][] = data
    ? [
        ["Claude", data.claudeConfigured],
        ["Codex", data.codexConfigured],
        ["Gitleaks", data.gitleaksConfigured],
        ["Semgrep", data.semgrepConfigured],
        [vi ? "Trình duyệt kiểm thử" : "Test browser", data.browserConfigured],
      ]
    : [];

  return (
    <div className="space-y-6">
      <PageHeader
        title={vi ? "Cài đặt" : "Settings"}
        description={
          vi
            ? "Thay đổi có hiệu lực ngay, không cần khởi động lại."
            : "Changes take effect right away, without a restart."
        }
        actions={
          owned.length > 0 && (
            <Button variant="outline" disabled={!writable || busy} onClick={() => setDialog("reset")}>
              {vi ? "Về mặc định" : "Restore defaults"}
            </Button>
          )
        }
      />
      <Link className="mr-4 text-link underline" href="/first-run">
        {vi ? "Mở hướng dẫn lần đầu" : "Open first run guide"}
      </Link>
      <Link className="text-link underline" href="/diagnostics">
        {vi ? "Báo lỗi" : "Report an error"}
      </Link>
      <p role="status" className={notice && !notice.bad ? "text-sm" : "sr-only"}>
        {notice && !notice.bad ? notice.text : ""}
      </p>
      {notice?.bad && (
        <p role="alert" className="text-sm text-danger">
          {notice.text}
        </p>
      )}
      <RunModes />
      {error === "owner" ? (
        <p role="alert">
          {vi ? "Chỉ chủ sở hữu có thể xem trang này." : "Only the owner can see this page."}
        </p>
      ) : error ? (
        <p role="alert">
          {vi ? "Không tải được dữ liệu" : "Could not load data"}{" "}
          <Button variant="link" className="underline" onClick={() => void load()}>
            {vi ? "Thử lại" : "Try again"}
          </Button>
        </p>
      ) : !data ? (
        <p role="status">{vi ? "Đang tải…" : "Loading…"}</p>
      ) : (
        <div className="grid items-start gap-4 lg:grid-cols-2">
          <Group
            title={vi ? "Chung" : "General"}
            action={
              <Button
                size="sm"
                variant="outline"
                disabled={!writable || busy}
                aria-label={vi ? "Sửa ngôn ngữ và múi giờ" : "Edit language and time zone"}
                onClick={() => {
                  setLanguage(String(detail("language")?.value ?? ""));
                  setTimezone(data.timezone);
                  setDialog("general");
                }}
              >
                {vi ? "Sửa" : "Edit"}
              </Button>
            }
          >
            <Row
              name={names.language!}
              hint={
                vi
                  ? "Người đã tự chọn ngôn ngữ thì giữ lựa chọn của mình."
                  : "People who picked a language keep their choice."
              }
            >
              {languages[String(detail("language")?.value)] ?? (vi ? "Chưa đặt" : "Not set")}
            </Row>
            <Row
              name={names.timezone!}
              hint={vi ? "Dùng để tính hạn mức theo ngày." : "Used for daily limits."}
            >
              {data.timezone}
            </Row>
          </Group>
          <CodeGraphSettings
            data={data}
            busy={busy}
            onToggle={() =>
              void apply([
                change("code_map_prompt", detail("code_map_prompt")?.value === "on" ? "off" : "on"),
              ])
            }
            onEdit={() => {
              setMapTokens(Number(detail("code_map_prompt_tokens")?.value ?? 1500));
              setDialog("code-map");
            }}
          />
          <Group title={vi ? "Đăng nhập" : "Sign in"}>
            <Row name={vi ? "Đăng nhập bằng mật khẩu" : "Sign in with a password"}>
              {passwordLoadError ? (
                <Button variant="link" onClick={loadPassword}>
                  {vi ? "Không tải được. Thử lại" : "Could not load. Try again"}
                </Button>
              ) : !passwordSetting ? (
                <span role="status">{vi ? "Đang tải…" : "Loading…"}</span>
              ) : (
                <Switch
                  checked={passwordSetting.required}
                  aria-label={vi ? "Đăng nhập bằng mật khẩu" : "Sign in with a password"}
                  disabled={!writable || busy}
                  onClick={() => (passwordSetting.required ? setDialog("password") : void savePassword(true))}
                />
              )}
            </Row>
            {passwordError && dialog !== "password" && (
              <p role="alert">{vi ? "Không lưu được. Thử lại." : "Could not save. Try again."}</p>
            )}
          </Group>
          <Group title={vi ? "Tính năng" : "Features"}>
            {(["knowledge", "dependencies", "previews"] as const).map((key) => {
              const value = data[key];
              const changeable = detail(key)?.changeable ?? false;
              const reason = detail(key)?.reason;
              return (
                <Row key={key} name={names[key]!} hint={(reason && locked[reason]) || hints[key]}>
                  <Switch
                    checked={value}
                    aria-label={names[key]}
                    disabled={!writable || busy || !changeable}
                    onClick={() => void apply([change(key, value ? "off" : "on")])}
                  />
                </Row>
              );
            })}
          </Group>
          {fix && (
            <Group
              title={names.manager_fix!}
              description={vi ? "Áp dụng từ lỗi kế tiếp." : "Applies from the next error."}
              action={
                <Button
                  size="sm"
                  variant="outline"
                  aria-label={vi ? "Sửa giới hạn Manager" : "Edit Manager limits"}
                  disabled={!writable || busy || !detail("manager_fix")?.changeable}
                  onClick={() => {
                    setPerTask(fix.perTask);
                    setPerRequest(fix.perRequest);
                    setDialog("manager");
                  }}
                >
                  {vi ? "Sửa" : "Edit"}
                </Button>
              }
            >
              <Row
                name={vi ? "Tự tìm nguyên nhân và chạy tiếp" : "Find the cause and continue"}
                hint={
                  vi
                    ? "Tắt thì app chỉ chạy lại theo luật cũ rồi chờ bạn."
                    : "When off, the app only retries by the old rules, then waits for you."
                }
              >
                <Switch
                  checked={fix.enabled}
                  aria-label={vi ? "Tự tìm nguyên nhân và chạy tiếp" : "Find the cause and continue"}
                  disabled={!writable || busy || !detail("manager_fix")?.changeable}
                  onClick={() => void apply([change("manager_fix", { ...fix, enabled: !fix.enabled })])}
                />
              </Row>
              <Row name={vi ? "Số cách thử cho một task" : "Different approaches for one task"}>
                {fix.perTask}
              </Row>
              <Row
                name={vi ? "Số lần xử lý cho một yêu cầu" : "Fixes for one request"}
                hint={
                  vi
                    ? "Hết số lần thì Manager dừng và hỏi bạn."
                    : "When they run out, the Manager stops and asks you."
                }
              >
                {fix.perRequest}
              </Row>
            </Group>
          )}
          <div className="grid gap-2 lg:col-span-2">
            <DailyLimits projectId={projectId || null} onChanged={() => void load()} />
            <p className="text-sm text-muted-foreground">
              {vi ? "Project chưa đặt riêng thì dùng " : "Projects without their own limit use "}
              {new Intl.NumberFormat(locale).format(data.projectDayTokens)}
              {vi ? " token mỗi ngày." : " tokens per day."}
            </p>
          </div>
          <Group title={vi ? "Model khi để Tự động" : "Models for Automatic"}>
            <Row name={vi ? "Việc nhẹ và việc khó của từng loại CLI" : "Light and hard work of each CLI"}>
              <Link className="text-link underline" href="/workspace/assignments">
                {vi ? "Sang Phân công" : "Go to Assignments"}
              </Link>
            </Row>
          </Group>
          <Group
            title={vi ? "Khóa bí mật" : "Secrets"}
            description={vi ? "App không bao giờ hiện giá trị." : "The app never shows the values."}
          >
            <Row name={vi ? "Khóa mã hóa" : "Encryption key"}>{present(data.keyConfigured)}</Row>
            <Row name="GitHub token">
              <Link className="text-link underline" href="/workspace/repositories">
                {vi ? "Xem ở từng repo" : "See each repository"}
              </Link>
            </Row>
          </Group>
          <Group title={vi ? "Công cụ trên máy" : "Tools on this machine"}>
            {tools.map(([name, value]) => (
              <Row key={name} name={name}>
                {present(value)}
              </Row>
            ))}
          </Group>
        </div>
      )}
      <Dialog open={dialog !== null} onOpenChange={(open) => !open && !busy && closeDialog()}>
        {dialog === "password" && (
          <DialogContent>
            <DialogTitle>{vi ? "Tắt đăng nhập bằng mật khẩu?" : "Turn off password sign-in?"}</DialogTitle>
            <DialogDescription>
              {vi
                ? "Bất kỳ ai và chương trình nào trên máy tính này đều có thể mở YuCrew."
                : "Anybody and any program on this computer can open YuCrew."}
            </DialogDescription>
            <form
              className="mt-4 grid gap-4"
              onSubmit={(event) => {
                event.preventDefault();
                void savePassword(false);
              }}
            >
              <label htmlFor="confirm-password">{vi ? "Mật khẩu" : "Password"}</label>
              <Input
                id="confirm-password"
                type="password"
                autoComplete="current-password"
                value={password}
                onChange={(event) => setPassword(event.target.value)}
              />
              {passwordError && (
                <p role="alert">
                  {passwordError === "wrong"
                    ? vi
                      ? "Mật khẩu không đúng"
                      : "Incorrect password"
                    : passwordError === "throttled"
                      ? vi
                        ? "Quá nhiều lần thử. Vui lòng chờ."
                        : "Too many attempts. Please wait."
                      : vi
                        ? "Không lưu được. Thử lại."
                        : "Could not save. Try again."}
                </p>
              )}
              <div className="flex justify-end gap-2">
                <Button type="button" variant="outline" disabled={busy} onClick={closeDialog}>
                  {vi ? "Hủy" : "Cancel"}
                </Button>
                <Button type="submit" disabled={!writable || busy || !password}>
                  {busy ? (vi ? "Đang lưu…" : "Saving…") : vi ? "Tắt" : "Turn off"}
                </Button>
              </div>
            </form>
          </DialogContent>
        )}
        {dialog === "general" && data && (
          <DialogContent>
            <DialogTitle className="text-lg font-semibold">{vi ? "Chung" : "General"}</DialogTitle>
            <DialogDescription className="mt-1 text-sm text-muted-foreground">
              {vi
                ? "Đổi múi giờ thì ngày tính hạn mức đổi theo. Phần đã dùng vẫn thuộc ngày cũ."
                : "Changing the time zone moves the daily limit's day. Tokens already used stay on their day."}
            </DialogDescription>
            <form
              className="mt-4 grid gap-4"
              onSubmit={(event) => {
                event.preventDefault();
                const changes: Change[] = [];
                if (language !== String(detail("language")?.value ?? ""))
                  changes.push(change("language", language || null));
                if (timezone !== data.timezone) changes.push(change("timezone", timezone));
                if (changes.length) void apply(changes);
                else setDialog(null);
              }}
            >
              <SelectField label={names.language} layout="stacked">
                <Select value={language} onChange={(event) => setLanguage(event.target.value)}>
                  {/* Bỏ đặt là về mặc định, nên không cho chọn khi giá trị đến từ file cấu hình. */}
                  {detail("language")?.source !== "environment" && (
                    <option value="">{vi ? "Chưa đặt" : "Not set"}</option>
                  )}
                  {Object.entries(languages).map(([value, label]) => (
                    <option key={value} value={value}>
                      {label}
                    </option>
                  ))}
                </Select>
              </SelectField>
              <SelectField label={names.timezone} layout="stacked">
                <Select value={timezone} onChange={(event) => setTimezone(event.target.value)}>
                  {timezones(data.timezone).map((value) => (
                    <option key={value}>{value}</option>
                  ))}
                </Select>
              </SelectField>
              <div className="flex justify-end gap-2">
                <Button type="button" variant="outline" disabled={busy} onClick={() => setDialog(null)}>
                  {vi ? "Hủy" : "Cancel"}
                </Button>
                <Button type="submit" disabled={!writable || busy}>
                  {vi ? "Lưu" : "Save"}
                </Button>
              </div>
            </form>
          </DialogContent>
        )}
        {dialog === "manager" && fix && (
          <DialogContent>
            <DialogTitle className="text-lg font-semibold">{names.manager_fix}</DialogTitle>
            <DialogDescription>
              {vi ? "Đặt giới hạn cho các lần xử lý." : "Set limits for fixes."}
            </DialogDescription>
            <form
              className="mt-4 grid gap-4"
              onSubmit={(event) => {
                event.preventDefault();
                if (
                  Number.isInteger(perTask) &&
                  perTask >= 1 &&
                  perTask <= 5 &&
                  Number.isInteger(perRequest) &&
                  perRequest >= 1 &&
                  perRequest <= 30
                )
                  void apply([change("manager_fix", { ...fix, perTask, perRequest })]);
              }}
            >
              <label>
                {vi ? "Số cách thử cho một task" : "Different approaches for one task"}
                <input
                  className="block w-full rounded-md border border-input bg-background p-2"
                  type="number"
                  min="1"
                  max="5"
                  required
                  value={perTask}
                  onChange={(e) => setPerTask(e.currentTarget.valueAsNumber)}
                />
              </label>
              <label>
                {vi ? "Số lần xử lý cho một yêu cầu" : "Fixes for one request"}
                <input
                  className="block w-full rounded-md border border-input bg-background p-2"
                  type="number"
                  min="1"
                  max="30"
                  required
                  value={perRequest}
                  onChange={(e) => setPerRequest(e.currentTarget.valueAsNumber)}
                />
              </label>
              <div className="flex justify-end gap-2">
                <Button type="button" variant="outline" onClick={() => setDialog(null)}>
                  {vi ? "Hủy" : "Cancel"}
                </Button>
                <Button type="submit" disabled={!writable || busy}>
                  {vi ? "Lưu" : "Save"}
                </Button>
              </div>
            </form>
          </DialogContent>
        )}
        {dialog === "code-map" && (
          <DialogContent>
            <DialogTitle>{names.code_map_prompt_tokens}</DialogTitle>
            <DialogDescription>
              {vi ? "Áp dụng từ stage tiếp theo." : "Applies from the next stage."}
            </DialogDescription>
            <form
              className="mt-4 grid gap-4"
              onSubmit={(event) => {
                event.preventDefault();
                if (Number.isInteger(mapTokens) && mapTokens >= 1 && mapTokens <= 1500)
                  void apply([change("code_map_prompt_tokens", mapTokens)]);
              }}
            >
              <label>
                {names.code_map_prompt_tokens}
                <Input
                  type="number"
                  min="1"
                  max="1500"
                  required
                  value={Number.isNaN(mapTokens) ? "" : mapTokens}
                  onChange={(event) => setMapTokens(event.currentTarget.valueAsNumber)}
                />
              </label>
              <div className="flex justify-end gap-2">
                <Button type="button" variant="outline" disabled={busy} onClick={closeDialog}>
                  {vi ? "Hủy" : "Cancel"}
                </Button>
                <Button type="submit" disabled={!writable || busy}>
                  {vi ? "Lưu" : "Save"}
                </Button>
              </div>
            </form>
          </DialogContent>
        )}
        {dialog === "reset" && (
          <DialogContent>
            <DialogTitle className="text-lg font-semibold">
              {vi ? "Đưa các mục này về mặc định?" : "Restore these to their defaults?"}
            </DialogTitle>
            <DialogDescription className="mt-1 text-sm text-muted-foreground">
              {vi
                ? "Dùng lại giá trị trong file cấu hình. Hạn mức token không đổi."
                : "The configuration file's values are used again. Token limits do not change."}
            </DialogDescription>
            <ul className="mt-4 list-disc space-y-1 pl-5 text-sm">
              {owned.map((key) => (
                <li key={key}>{names[key]}</li>
              ))}
            </ul>
            <div className="mt-4 flex justify-end gap-2">
              <Button variant="outline" disabled={busy} onClick={() => setDialog(null)}>
                {vi ? "Hủy" : "Cancel"}
              </Button>
              <Button
                disabled={!writable || busy}
                onClick={() => void apply(owned.map((key) => change(key, null)))}
              >
                {vi ? "Về mặc định" : "Restore defaults"}
              </Button>
            </div>
          </DialogContent>
        )}
      </Dialog>
    </div>
  );
}

function Group({
  title,
  description,
  action,
  children,
}: {
  title: string;
  description?: string;
  action?: React.ReactNode;
  children: React.ReactNode;
}) {
  return (
    <section className="min-w-0 rounded-xl border border-border bg-card p-4 sm:p-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold">{title}</h2>
          {description && <p className="text-sm text-muted-foreground">{description}</p>}
        </div>
        {action}
      </div>
      <dl className="mt-3 divide-y divide-border">{children}</dl>
    </section>
  );
}

function Row({ name, hint, children }: { name: string; hint?: React.ReactNode; children: React.ReactNode }) {
  return (
    <div className="flex items-center justify-between gap-4 py-3 text-sm">
      <dt className="min-w-0 flex-1">
        <span className="font-medium">{name}</span>
        {hint && <span className="block text-muted-foreground">{hint}</span>}
      </dt>
      <dd className="max-w-[60%] shrink-0 break-words text-right">{children}</dd>
    </div>
  );
}
