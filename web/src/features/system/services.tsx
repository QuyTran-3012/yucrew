import { Button } from "@/components/ui/button";
import { StatusBadge } from "@/components/status-badge";
import { duration } from "./messages";
import type { useSystem } from "./use-system";
export function Services({ system }: { system: ReturnType<typeof useSystem> }) {
  const {
    view,
    t,
    names,
    states,
    actions,
    locale,
    date,
    size,
    pending,
    disabled,
    reason,
    setMessage,
    setDialogMessage,
    key: keyRef,
    setService,
    setDialog,
    setLogs,
    loadLogs,
    lines,
    setAction,
    setMode,
  } = system;
  if (!view) return null;
  return (
    <section className="space-y-4 rounded-xl border border-border bg-card p-4">
      <div className="flex flex-wrap items-center justify-between gap-2 [&>span]:max-w-full [&>span]:whitespace-normal">
        <h2 className="font-semibold">{t("Dịch vụ", "Services")}</h2>
        <StatusBadge
          code={
            view.services.some((s) => s.state === "failed")
              ? "failed"
              : view.services.every((s) => s.state === "running")
                ? "ready"
                : "outdated"
          }
          label={
            view.services.some((s) => s.state === "failed")
              ? t(
                  `${view.services.filter((s) => s.state === "failed").length} dịch vụ lỗi`,
                  `${view.services.filter((s) => s.state === "failed").length} service failed`,
                )
              : view.services.every((s) => s.state === "running")
                ? t("Tất cả đang chạy", "All running")
                : t("Một số dịch vụ chưa chạy", "Some services are not running")
          }
        />
      </div>
      {view.services.map((s) => (
        <div
          key={s.id}
          className="grid min-w-0 gap-1 border-t border-border py-3 md:grid-cols-[minmax(0,1.1fr)_minmax(0,1fr)_minmax(0,1.1fr)_minmax(0,1.4fr)] md:items-center md:gap-3"
        >
          <div className="min-w-0 break-words">
            <strong>{names[s.id]}</strong>
            <p className="text-sm text-muted-foreground">
              {
                {
                  database: "PostgreSQL 17",
                  api: t("Trả dữ liệu cho web", "Serves data to the web app"),
                  web: t("Trang bạn đang xem", "The page you are looking at"),
                  proxy: t("Địa chỉ HTTPS của app", "The app’s HTTPS address"),
                  worker: t("Chạy các stage", "Runs the stages"),
                  timer: t("Sao lưu và báo cáo", "Backups and reports"),
                  preview: t("Mở web của từng yêu cầu", "Opens each request’s web app"),
                }[s.id]
              }
            </p>
            {!view.services.every((item) => item.version === view.services[0]?.version) && s.version && (
              <p className="text-sm text-muted-foreground">
                {t("Phiên bản", "Version")}: {s.version}
              </p>
            )}
          </div>
          <div className="w-fit max-w-full [&>span]:max-w-full [&>span]:whitespace-normal">
            <StatusBadge
              code={
                s.state === "running"
                  ? "ready"
                  : s.state === "starting" || s.state === "stopping"
                    ? "outdated"
                    : s.state
              }
              label={
                s.state === "failed" && s.restarts
                  ? t(`Tự khởi động lại ${s.restarts} lần`, `Restarted ${s.restarts} times`)
                  : states[s.state]
              }
            />
          </div>
          <div className="min-w-0 text-sm text-muted-foreground" title={date(s.since)}>
            {s.since ? duration(s.since, view.checkedAt, locale) : t("Chưa có số liệu", "No data")} ·{" "}
            <span className="whitespace-nowrap">
              CPU{" "}
              {s.cpuPercent == null
                ? t("Chưa có số liệu", "No data")
                : `${new Intl.NumberFormat(locale).format(s.cpuPercent)}%`}
            </span>{" "}
            · <span className="whitespace-nowrap">RAM {size(s.memoryBytes)}</span>
            {s.lastExit && (
              <p>
                {t("Dừng lần cuối", "Last stopped")}{" "}
                {new Intl.DateTimeFormat(locale, { timeStyle: "short" }).format(new Date(s.lastExit.at))}
              </p>
            )}
            {(pending[s.id] || s.pending) && (
              <p role="status">
                {actions[pending[s.id]?.action ?? s.pending!.action]} · {t("Đang xử lý", "In progress")}{" "}
                {s.pending?.waitsFor
                  ? t(`· chờ ${s.pending.waitsFor} stage`, `· waits for ${s.pending.waitsFor} stages`)
                  : ""}
              </p>
            )}
          </div>
          <div className="flex flex-wrap gap-2 md:justify-end">
            {s.actions.map((a) => (
              <Button
                key={a}
                size="sm"
                variant={a === "stop" ? "ghost" : "outline"}
                disabled={disabled || (a !== "logs" && (!!pending[s.id] || !!s.pending))}
                title={disabled ? reason : undefined}
                onClick={() => {
                  setMessage("");
                  setDialogMessage("");
                  keyRef.current = crypto.randomUUID();
                  setService(s);
                  if (a === "logs") {
                    setDialog("logs");
                    setLogs(null);
                    void loadLogs(s.id, lines);
                  } else if (a === "start") {
                    setAction(a);
                    setMode("now");
                    setDialog("action");
                  } else {
                    setAction(a);
                    setMode("wait");
                    setDialog("action");
                  }
                }}
              >
                {actions[a]}
              </Button>
            ))}
          </div>
        </div>
      ))}
      {view.services.every((s) => s.version === view.services[0]?.version) && view.services[0]?.version && (
        <p className="text-sm text-muted-foreground">
          {t("Phiên bản", "Version")}: {view.services[0].version}
        </p>
      )}
    </section>
  );
}
