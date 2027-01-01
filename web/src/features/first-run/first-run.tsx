"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useLocale } from "@/lib/i18n/provider";
import { useStudio } from "@/lib/studio-provider";
import { useWritable } from "@/components/async-state";
import type { FirstRunView, FirstRunWrite } from "@/lib/studio-client";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";

const words = {
  vi: {
    guide: "Hướng dẫn lần đầu",
    start: "Chọn cách bắt đầu",
    intro: "Chọn một cách để bắt đầu. Bạn có thể đổi sang cách còn lại bất cứ lúc nào.",
    trial: "Dùng thử",
    trialBody: "Thử quy trình trước. Không gọi model và không gửi gì lên GitHub.",
    real: "Thiết lập để làm việc thật",
    realBody: "Cấu hình, kiểm tra và bật CLI trước khi gửi request thật.",
    steps: [
      "Cất file khôi phục",
      "Kiểm tra máy",
      "Chọn cách chạy",
      "CLI viết mã",
      "Project GitHub",
      "Request đầu tiên",
    ],
    states: { done: "Đã xong", current: "Đang làm", waiting: "Đang chờ", skipped: "Để sau" },
    recoveryBody: "Cất file này ở nơi an toàn, ngoài máy này, phòng khi bạn quên mật khẩu.",
    recoveryLabel: "Tôi đã cất file khôi phục ở nơi an toàn.",
    reminder:
      "Hãy cất file khôi phục trước khi tiếp tục. Bạn có thể làm sau; lời nhắc này sẽ còn cho tới khi hoàn tất.",
    machineBody: "Kiểm tra Docker Compose, dung lượng trống, Git, Gitleaks và Semgrep.",
    check: "Kiểm tra lại",
    runBody:
      "YuCrew điều khiển Docker trên máy này. Agent chạy lệnh thật trong container bị giới hạn. Nhà cung cấp model tính phí trực tiếp cho bạn.",
    trialOnly: "Chỉ dùng thử",
    realMode: "Cho phép chạy thật",
    limit: "Giới hạn token mỗi ngày cho project",
    budgetHint: "Đề xuất: 2.000.000 token/ngày",
    confirm: "Tôi hiểu agent chạy lệnh thật trong Docker và model có thể phát sinh phí.",
    confirmSettings: "Xác nhận để mở cài đặt chạy thật.",
    cliBody: "Chỉ cần bật một CLI để gửi request thật.",
    cliLink: "Mở CLI và tài khoản",
    projectBody: "Chọn project có sẵn hoặc tạo project mẫu để xem thử.",
    projectLink: "Mở project có sẵn",
    sampleProject: "Tạo project mẫu",
    requestBody: "Mô tả thay đổi bạn muốn làm.",
    requestHint: "Thêm trang giới thiệu dùng tốt trên điện thoại.",
    send: "Gửi request",
    next: "Tiếp",
    back: "Quay lại",
    later: "Để sau",
    close: "Đóng hướng dẫn",
    reopen: "Mở hướng dẫn lần đầu",
    settings: "Mở cài đặt",
    requests: "Mở Requests",
    waiting: "Sau khi gửi, YuCrew lập kế hoạch rồi chờ bạn duyệt.",
    unknown: "Chưa rõ kết quả. Thử lại cùng khóa lệnh.",
    retry: "Thử lại cùng khóa",
    offline: "Mất kết nối. Kết nối lại để thay đổi.",
    owner: "Chỉ chủ sở hữu có thể thay đổi hướng dẫn này.",
    failed: "Không tải được hướng dẫn. Hãy thử lại.",
    refresh: "Thử lại",
    noData: "Chưa có số liệu",
    realOff: "Chạy thật đang tắt. Mở cài đặt để bật; trạng thái sẽ được kiểm tra lại từ máy chủ.",
    reasons: {
      recovery_not_confirmed: "Chưa xác nhận đã cất file khôi phục.",
      machine_status_unavailable: "Chưa có kết quả kiểm tra máy.",
      machine_status_stale: "Kết quả kiểm tra máy đã cũ.",
      machine_tool_unavailable: "Thiếu công cụ quét bảo mật.",
      machine_storage_unknown: "Chưa có số liệu dung lượng trống.",
      machine_storage_low: "Cần ít nhất 5 GiB dung lượng trống.",
      worker_missing: "Worker chưa chạy.",
      worker_stale: "Worker chưa phản hồi gần đây.",
      worker_lost: "Worker đã mất kết nối.",
      worker_never: "Worker chưa từng khởi động.",
      worker_unavailable: "Worker chưa sẵn sàng.",
      service_paused: "Dịch vụ đang tạm dừng.",
      run_mode_not_chosen: "Chọn cách chạy để tiếp tục.",
      real_execution_off: "Chạy thật đang tắt.",
      trial_mode: "Đã bỏ qua trong chế độ dùng thử.",
      no_enabled_cli: "Chưa có CLI nào được bật.",
      no_usable_cli: "Chưa có CLI nào đăng nhập và dùng được.",
      repository_not_connected: "Chưa kết nối repository.",
      first_request_not_sent: "Chưa gửi request đầu tiên.",
      left_for_later: "Bạn đã để bước này làm sau.",
    } as Record<string, string>,
    errors: {
      offline: "Mất kết nối. Kết nối lại để thay đổi.",
      not_found: "Chỉ chủ sở hữu có thể thay đổi hướng dẫn này.",
      owner_only: "Chỉ chủ sở hữu có thể thay đổi hướng dẫn này.",
      invalid_csrf: "Phiên đã hết hạn. Hãy đăng nhập lại.",
      invalid_request: "Yêu cầu không hợp lệ.",
      invalid_idempotency_key: "Khóa lệnh không hợp lệ. Hãy thử lại.",
      idempotency_conflict: "Khóa lệnh đã được dùng cho thay đổi khác.",
      stale_revision: "Dữ liệu vừa đổi ở nơi khác. Hãy tải lại rồi thử.",
      precondition_required: "Phiên bản đã cũ. Hãy tải lại rồi thử.",
      response_lost: "Chưa rõ kết quả. Thử lại cùng khóa lệnh.",
    } as Record<string, string>,
  },
  en: {
    guide: "First run guide",
    start: "Choose how to begin",
    intro: "Pick one way to begin. You can change to the other at any time.",
    trial: "Try it out",
    trialBody: "Try the workflow first. No model is called and nothing is sent to GitHub.",
    real: "Set up for real work",
    realBody: "Configure, check, and enable a CLI before sending a real request.",
    steps: [
      "Keep recovery file",
      "Check this machine",
      "Choose run mode",
      "Coding CLI",
      "GitHub project",
      "First request",
    ],
    states: { done: "Done", current: "Current", waiting: "Waiting", skipped: "Later" },
    recoveryBody: "Keep this file somewhere safe away from this machine in case you forget your password.",
    recoveryLabel: "I have kept the recovery file somewhere safe.",
    reminder:
      "Keep the recovery file before continuing. You can do this later; this reminder stays until you finish.",
    machineBody: "Check Docker Compose, free disk space, Git, Gitleaks, and Semgrep.",
    check: "Check again",
    runBody:
      "YuCrew controls Docker on this machine. Agents run real commands inside restricted containers. Your model provider charges you directly.",
    trialOnly: "Trial only",
    realMode: "Allow real execution",
    limit: "Project daily token limit",
    budgetHint: "Suggested: 2,000,000 tokens/day",
    confirm: "I understand agents run real commands in Docker and models may incur charges.",
    confirmSettings: "Confirm to open real execution settings.",
    cliBody: "One enabled CLI is enough to send a real request.",
    cliLink: "Open CLI and accounts",
    projectBody: "Choose an existing project or create a sample project to explore.",
    projectLink: "Open existing project",
    sampleProject: "Create sample project",
    requestBody: "Describe the change you want to make.",
    requestHint: "Add an about page that works on phones.",
    send: "Send request",
    next: "Next",
    back: "Back",
    later: "Later",
    close: "Close guide",
    reopen: "Open first run guide",
    settings: "Open settings",
    requests: "Open Requests",
    waiting: "After sending, YuCrew prepares a plan and waits for your approval.",
    unknown: "Result unknown. Retry with the same command key.",
    retry: "Retry with the same key",
    offline: "Disconnected. Reconnect to make changes.",
    owner: "Only the owner can change this guide.",
    failed: "Could not load the guide. Try again.",
    refresh: "Try again",
    noData: "No data",
    realOff:
      "Real execution is off. Open settings to enable it; the state will be checked again by the server.",
    reasons: {
      recovery_not_confirmed: "Confirm that you kept the recovery file.",
      machine_status_unavailable: "Machine check has not run.",
      machine_status_stale: "Machine check is out of date.",
      machine_tool_unavailable: "Security scan tools are missing.",
      machine_storage_unknown: "Free disk space is unavailable.",
      machine_storage_low: "At least 5 GiB of free space is required.",
      worker_missing: "Worker is not running.",
      worker_stale: "Worker has not checked in recently.",
      worker_lost: "Worker lost its connection.",
      worker_never: "Worker has not started yet.",
      worker_unavailable: "Worker is not ready.",
      service_paused: "Service is paused.",
      run_mode_not_chosen: "Choose a run mode to continue.",
      real_execution_off: "Real execution is off.",
      trial_mode: "Skipped in trial mode.",
      no_enabled_cli: "No CLI is enabled.",
      no_usable_cli: "No signed in, usable CLI is available.",
      repository_not_connected: "No repository is connected.",
      first_request_not_sent: "The first request has not been sent.",
      left_for_later: "You left this step for later.",
    } as Record<string, string>,
    errors: {
      offline: "Disconnected. Reconnect to make changes.",
      not_found: "Only the owner can change this guide.",
      owner_only: "Only the owner can change this guide.",
      invalid_csrf: "Your session ended. Sign in again.",
      invalid_request: "The request is not valid.",
      invalid_idempotency_key: "The command key is invalid. Try again.",
      idempotency_conflict: "This command key was used for a different change.",
      stale_revision: "Data changed elsewhere. Reload and try again.",
      precondition_required: "The version is out of date. Reload and try again.",
      response_lost: "Result unknown. Retry with the same command key.",
    } as Record<string, string>,
  },
} as const;
export const firstRunReasonMessages = words.vi.reasons;
export const firstRunErrorMessages = words.vi.errors;

export default function FirstRunPage() {
  const { client } = useStudio();
  const { locale } = useLocale();
  const writable = useWritable();
  const t = words[locale === "vi" ? "vi" : "en"];
  const [data, setData] = useState<FirstRunView | null>(null);
  const [error, setError] = useState("");
  const [failed, setFailed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [offline, setOffline] = useState(false);
  const [realConfirmed, setRealConfirmed] = useState(false);
  const [selected, setSelected] = useState(0);
  const pending = useRef<FirstRunWrite | null>(null);
  const load = useCallback(async () => {
    if (!client) return;
    try {
      const next = await client.firstRun();
      setData(next);
      setFailed(false);
      setError("");
      const current = next.steps.findIndex((step) => step.state === "current");
      if (current >= 0) setSelected(current);
    } catch (reason) {
      setFailed(true);
      const code = reason instanceof Error ? reason.message : "response_lost";
      setError(code === "not_found" ? t.owner : t.failed);
    }
  }, [client, t]);
  useEffect(() => {
    void Promise.resolve().then(load);
  }, [load]);
  useEffect(() => {
    const check = () => setOffline(!navigator.onLine);
    check();
    window.addEventListener("online", check);
    window.addEventListener("offline", check);
    return () => {
      window.removeEventListener("online", check);
      window.removeEventListener("offline", check);
    };
  }, []);
  async function change(fields: Omit<FirstRunWrite, "revision" | "etag" | "idempotencyKey">, retry = false) {
    if (!client || !data || busy || !writable || offline) return;
    if (!retry || !pending.current)
      pending.current = {
        ...fields,
        revision: data.revision,
        etag: data.etag,
        idempotencyKey: crypto.randomUUID(),
      };
    setBusy(true);
    setError("");
    try {
      const updated = await client.changeFirstRun(pending.current);
      setData(updated);
      const current = updated.steps.findIndex((item) => item.state === "current");
      if (current >= 0) setSelected(current);
      pending.current = null;
    } catch (reason) {
      const code = reason instanceof Error ? reason.message : "response_lost";
      if (code === "response_lost") setError(t.unknown);
      else {
        pending.current = null;
        await load();
        setError(t.errors[code] ?? t.reasons[code] ?? code);
      }
    } finally {
      setBusy(false);
    }
  }
  const disabled = !writable || offline || busy;
  if (failed || !data)
    return (
      <main className="mx-auto max-w-3xl space-y-4 p-6">
        <h1 className="text-2xl font-semibold">{t.guide}</h1>
        <p role="alert">{error || t.failed}</p>
        <Button onClick={() => void load()}>{t.refresh}</Button>
      </main>
    );
  if (data.closed)
    return (
      <main className="mx-auto max-w-3xl space-y-4 p-6">
        <h1 className="text-2xl font-semibold">
          {data.steps[5]?.state === "done"
            ? locale === "vi"
              ? "Request đã được gửi"
              : "Request sent"
            : t.guide}
        </h1>
        {data.steps[5]?.state === "done" && (
          <p>
            {locale === "vi"
              ? "YuCrew sẽ lập kế hoạch rồi chờ bạn duyệt. Theo dõi request trong mục Requests."
              : "YuCrew will prepare a plan and wait for your approval. Follow the request under Requests."}
          </p>
        )}
        <Link href="/requests" className="text-link">
          {t.requests}
        </Link>
        <Button
          variant="secondary"
          disabled={!writable || offline || busy}
          onClick={() => void change({ closed: false })}
        >
          {t.reopen}
        </Button>
        {error && <p role="alert">{error}</p>}
        {offline && <p role="status">{t.offline}</p>}
      </main>
    );
  const step = data.steps[selected];
  const title = t.steps[selected];
  const reasonText = step.reason ? (t.reasons[step.reason] ?? step.reason) : null;
  const stateText = t.states[step.state];
  return (
    <main className="mx-auto grid min-w-0 max-w-6xl grid-cols-1 gap-6 p-4 text-foreground [overflow-wrap:anywhere] [&_button]:h-auto [&_button]:py-3 [&_button]:whitespace-normal md:grid-cols-[16rem_minmax(0,1fr)] md:p-8">
      <aside className="space-y-4">
        <div>
          <p className="font-semibold">YuCrew</p>
          <p className="text-sm text-muted-foreground">{t.guide}</p>
        </div>
        <nav aria-label={t.guide} className="grid gap-2">
          {data.steps.map((item, index) => (
            <button
              key={item.id}
              aria-current={index === selected ? "step" : undefined}
              onClick={() => setSelected(index)}
              className={`flex items-center justify-between gap-2 rounded-md border p-3 text-left ${index === selected ? "border-primary bg-accent" : "border-border"}`}
            >
              <span>
                {index + 1}. {t.steps[index]}
              </span>
              <span className="shrink-0 text-xs text-muted-foreground">{t.states[item.state]}</span>
            </button>
          ))}
        </nav>
        <Link href="/first-run" className="text-sm text-link">
          {t.reopen}
        </Link>
      </aside>
      <section className="space-y-5">
        {data.mode === null && (
          <>
            <header>
              <p className="text-sm text-muted-foreground">YuCrew</p>
              <h1 className="text-2xl font-semibold">{t.start}</h1>
              <p>{t.intro}</p>
            </header>
            <section className="grid gap-4 rounded-lg border border-border bg-card p-5 sm:grid-cols-2">
              <article className="space-y-3 rounded-md border border-border p-4">
                <h2 className="text-lg font-semibold">{t.trial}</h2>
                <p>{t.trialBody}</p>
                <Button disabled={disabled} onClick={() => void change({ mode: "trial" })}>
                  {t.trial}
                </Button>
              </article>
              <article className="space-y-3 rounded-md border border-border p-4">
                <h2 className="text-lg font-semibold">{t.real}</h2>
                <p>{t.realBody}</p>
                <Button variant="secondary" disabled={disabled} onClick={() => void change({ mode: "real" })}>
                  {t.real}
                </Button>
              </article>
            </section>
          </>
        )}
        {data.recoveryReminder && (
          <p className="rounded-md border border-warning p-3" role="status">
            {t.reminder}
          </p>
        )}
        {data.mode && (
          <p className="rounded-md border border-border p-3" role="status">
            {data.mode === "trial" ? t.trialBody : t.realBody}
          </p>
        )}
        {selected === 0 && (
          <>
            <header>
              <p className="text-sm text-muted-foreground">
                {locale === "vi" ? "Bước" : "Step"} 1 / 6 · {stateText}
              </p>
              <h1 className="text-2xl font-semibold">{title}</h1>
              <p>{t.recoveryBody}</p>
            </header>
            <section className="space-y-4 rounded-lg border border-border bg-card p-5">
              <div>
                <span className="block text-sm text-muted-foreground">{t.guide}</span>
                <code>~/.local/share/yucrew/backups/owner-recovery</code>
              </div>
              {reasonText && <p role="status">{reasonText}</p>}
              <label className="flex gap-3">
                <Checkbox
                  checked={data.recoveryConfirmed}
                  disabled={disabled}
                  onChange={(event) => void change({ recoveryConfirmed: event.target.checked })}
                />
                {t.recoveryLabel}
              </label>
            </section>
          </>
        )}
        {selected === 1 && (
          <>
            <header>
              <p className="text-sm text-muted-foreground">
                {locale === "vi" ? "Bước" : "Step"} 2 / 6 · {stateText}
              </p>
              <h1 className="text-2xl font-semibold">{title}</h1>
              <p>{t.machineBody}</p>
            </header>
            <section className="space-y-4 rounded-lg border border-border bg-card p-5">
              <p role="status">{reasonText ?? t.noData}</p>
              <Link
                className="inline-flex rounded-md bg-secondary px-4 py-2 text-secondary-foreground"
                href="/admin/system"
              >
                {t.check}
              </Link>
            </section>
          </>
        )}
        {selected === 2 && (
          <>
            <header>
              <p className="text-sm text-muted-foreground">
                {locale === "vi" ? "Bước" : "Step"} 3 / 6 · {stateText}
              </p>
              <h1 className="text-2xl font-semibold">{title}</h1>
              <p>{t.runBody}</p>
            </header>
            <section className="space-y-4 rounded-lg border border-border bg-card p-5">
              <div className="grid gap-3 sm:grid-cols-2">
                <Button
                  variant={data.mode === "trial" ? "default" : "secondary"}
                  disabled={disabled}
                  onClick={() => void change({ mode: "trial" })}
                >
                  {t.trialOnly}
                </Button>
                <Button
                  variant={data.mode === "real" ? "default" : "secondary"}
                  disabled={disabled}
                  onClick={() => void change({ mode: "real" })}
                >
                  {t.realMode}
                </Button>
              </div>
              <label className="block space-y-1">
                <span>{t.limit}</span>
                <p className="text-sm">
                  {data.dailyTokenLimit.toLocaleString(locale)}{" "}
                  {locale === "vi" ? "token mỗi ngày" : "tokens a day"}
                </p>
                <small className="block text-muted-foreground">{t.budgetHint}</small>
              </label>
              {data.mode === "real" && step.reason === "real_execution_off" && (
                <p className="rounded-md border border-warning p-3" role="alert">
                  {t.realOff}
                </p>
              )}
              {data.mode === "real" && (
                <label className="flex gap-3">
                  <Checkbox
                    checked={realConfirmed}
                    onChange={(event) => setRealConfirmed(event.target.checked)}
                  />
                  {t.confirm}
                </label>
              )}
              <p>{reasonText}</p>
              {data.mode === "real" && !realConfirmed ? (
                <p className="text-sm text-muted-foreground">{t.confirmSettings}</p>
              ) : (
                <Link className="text-link" href="/admin/settings">
                  {t.settings}
                </Link>
              )}
            </section>
          </>
        )}
        {selected === 3 && (
          <>
            <header>
              <p className="text-sm text-muted-foreground">
                {locale === "vi" ? "Bước" : "Step"} 4 / 6 · {stateText}
              </p>
              <h1 className="text-2xl font-semibold">{title}</h1>
              <p>{t.cliBody}</p>
            </header>
            <section className="space-y-4 rounded-lg border border-border bg-card p-5">
              <p role="status">{reasonText}</p>
              <Link className="text-link" href="/workspace/runtime">
                {t.cliLink}
              </Link>
            </section>
          </>
        )}
        {selected === 4 && (
          <>
            <header>
              <p className="text-sm text-muted-foreground">
                {locale === "vi" ? "Bước" : "Step"} 5 / 6 · {stateText}
              </p>
              <h1 className="text-2xl font-semibold">{title}</h1>
              <p>{t.projectBody}</p>
            </header>
            <section className="space-y-4 rounded-lg border border-border bg-card p-5">
              <p role="status">{reasonText}</p>
              <div className="flex flex-wrap gap-3">
                <Link className="text-link" href="/workspace/repositories">
                  {t.projectLink}
                </Link>
                <Link className="text-link" href="/projects/new">
                  {t.sampleProject}
                </Link>
              </div>
            </section>
          </>
        )}
        {selected === 5 && (
          <>
            <header>
              <p className="text-sm text-muted-foreground">
                {locale === "vi" ? "Bước" : "Step"} 6 / 6 · {stateText}
              </p>
              <h1 className="text-2xl font-semibold">{title}</h1>
              <p>{t.requestBody}</p>
            </header>
            <section className="space-y-4 rounded-lg border border-border bg-card p-5">
              <p>{t.requestHint}</p>
              <p>{t.waiting}</p>
              <Link
                className="inline-flex rounded-md bg-primary px-4 py-2 text-primary-foreground"
                href="/requests"
              >
                {t.send}
              </Link>
            </section>
          </>
        )}
        {error && (
          <p role="alert">
            {error}{" "}
            {error === t.unknown && (
              <Button variant="link" disabled={disabled} onClick={() => void change({}, true)}>
                {t.retry}
              </Button>
            )}
          </p>
        )}
        {!writable && <p role="status">{t.owner}</p>}
        {offline && <p role="status">{t.offline}</p>}
        <div className="flex flex-wrap justify-between gap-3 border-t border-border pt-4">
          <Button variant="link" onClick={() => setSelected(Math.max(0, selected - 1))}>
            {t.back}
          </Button>
          <div className="flex flex-wrap gap-2">
            <Button
              variant="secondary"
              disabled={disabled}
              onClick={() =>
                void change({ skippedSteps: [...new Set([...data.skippedSteps, selected + 1])] })
              }
            >
              {t.later}
            </Button>
            {selected < 5 && (
              <Button disabled={disabled} onClick={() => setSelected(Math.min(5, selected + 1))}>
                {t.next}
              </Button>
            )}
            <Button variant="ghost" disabled={disabled} onClick={() => void change({ closed: true })}>
              {t.close}
            </Button>
          </div>
        </div>
      </section>
    </main>
  );
}
