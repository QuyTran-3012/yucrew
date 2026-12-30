import { Checkbox } from "@/components/ui/checkbox";
import { Select } from "@/components/ui/select";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogTitle, DialogDescription } from "@/components/ui/dialog";
import { stageLabel } from "@/lib/registry";
import type { useSystem } from "./use-system";
export function SystemDialogs({ system }: { system: ReturnType<typeof useSystem> }) {
  const {
    dialog,
    setDialog,
    logRequest: logRequestRef,
    actions,
    action,
    service,
    names,
    t,
    dialogMessage,
    view,
    locale,
    mode,
    setMode,
    key: keyRef,
    busy,
    sendAction,
    lines,
    setLines,
    loadLogs,
    logs,
    setDialogMessage,
    fail,
    logState,
    cleanup,
    selected,
    setSelected,
    size,
    date,
    clean,
  } = system;
  return (
    <Dialog
      open={dialog !== null}
      onOpenChange={(open) => {
        if (!open) {
          setDialog(null);
          logRequestRef.current++;
        }
      }}
    >
      <DialogContent
        className={
          dialog === "logs"
            ? "max-h-[90vh] max-w-5xl overflow-y-auto"
            : "max-h-[90vh] max-w-lg overflow-y-auto"
        }
      >
        <DialogTitle className="text-xl font-semibold">
          {dialog === "action"
            ? `${actions[action]} ${service ? names[service.id] : ""}`
            : dialog === "logs"
              ? `Log · ${service ? names[service.id] : ""}`
              : t("Dọn đồ thừa", "Clean up")}
        </DialogTitle>
        <DialogDescription className="mt-1 text-sm text-muted-foreground">
          {dialog === "cleanup"
            ? t("Dữ liệu không bao giờ bị xóa ở đây.", "Data is never deleted here.")
            : dialog === "logs"
              ? t("Nhật ký đã được che thông tin bí mật.", "Secrets in logs are masked.")
              : t("Xác nhận trước khi thực hiện.", "Confirm before continuing.")}
        </DialogDescription>
        <p aria-live="polite">{dialogMessage}</p>
        {dialog === "action" && (
          <div className="space-y-4 text-sm text-muted-foreground">
            {service?.id === "worker" && !!view?.boxes.length && (
              <>
                <p>{t("Các stage đang chạy:", "Running stages:")}</p>
                <ul>
                  {view.boxes.map((b) => (
                    <li key={b.runId}>
                      {stageLabel(b.stageId, locale)} · {b.requestKey}
                    </li>
                  ))}
                </ul>
                <label className="flex items-start gap-3">
                  <input
                    type="radio"
                    name="mode"
                    checked={mode === "wait"}
                    onChange={() => {
                      setMode("wait");
                      keyRef.current = crypto.randomUUID();
                    }}
                  />{" "}
                  <span>
                    {t("Khi chạy xong", "When they are done")}
                    <span className="block text-sm text-muted-foreground">
                      {t("Chờ các stage đang chạy hoàn tất.", "Wait for the running stages to finish.")}
                    </span>
                  </span>
                </label>
                <label className="flex items-start gap-3">
                  <input
                    type="radio"
                    name="mode"
                    checked={mode === "now"}
                    onChange={() => {
                      setMode("now");
                      keyRef.current = crypto.randomUUID();
                    }}
                  />{" "}
                  <span>
                    {t("Ngay bây giờ, các stage sẽ chạy lại", "Now, they run again")}
                    <span className="block text-sm text-muted-foreground">
                      {t("Các stage đang chạy sẽ bắt đầu lại.", "The running stages will start again.")}
                    </span>
                  </span>
                </label>
              </>
            )}
            <div className="flex flex-wrap justify-end gap-2">
              <Button variant="outline" onClick={() => setDialog(null)}>
                {t("Đóng", "Close")}
              </Button>
              <Button
                variant={action === "stop" ? "destructive" : "default"}
                disabled={busy}
                onClick={() => void sendAction()}
              >
                {actions[action]}
              </Button>
            </div>
          </div>
        )}
        {dialog === "logs" && (
          <div className="space-y-4 text-sm text-muted-foreground">
            <div className="flex flex-wrap items-end gap-2">
              <label>
                {t("Số dòng", "Lines")}{" "}
                <Select
                  value={lines}
                  onChange={(e) => {
                    const count = Number(e.target.value) as 200 | 500 | 1000;
                    setLines(count);
                    if (service) void loadLogs(service.id, count);
                  }}
                >
                  <option>200</option>
                  <option>500</option>
                  <option>1000</option>
                </Select>
              </label>
              <Button variant="outline" onClick={() => service && void loadLogs(service.id, lines)}>
                {t("Làm mới", "Refresh")}
              </Button>
              <Button
                variant="outline"
                onClick={() =>
                  void navigator.clipboard
                    .writeText(
                      logs?.lines
                        .map((line) => `${line.stream === "stderr" ? "stderr: " : ""}${line.text}`)
                        .join("\n") ?? "",
                    )
                    .then(() => setDialogMessage(t("Đã chép.", "Copied.")))
                    .catch(fail)
                }
              >
                {t("Chép", "Copy")}
              </Button>
            </div>
            {logState === "loading" && <p>{t("Đang tải nhật ký…", "Loading logs…")}</p>}
            {logState === "error" && (
              <p role="alert">{t("Không tải được nhật ký.", "Could not load logs.")}</p>
            )}
            <div className="min-h-48 max-h-80 overflow-auto rounded border border-border p-3">
              <pre className="font-mono text-xs">
                {logs?.lines.map((line, i) => (
                  <span key={i}>
                    {line.stream === "stderr" && "stderr: "}
                    {line.text}
                    {"\n"}
                  </span>
                ))}
              </pre>
            </div>
            {logs?.cut && <p>{t("Nhật ký đã được cắt bớt.", "Earlier lines were omitted.")}</p>}
          </div>
        )}
        {dialog === "cleanup" && (
          <div className="space-y-4 text-sm text-muted-foreground">
            {cleanup?.items.map((item) => (
              <label key={item.id} className="block break-words">
                <Checkbox
                  checked={selected.includes(item.id)}
                  onChange={(e) => {
                    keyRef.current = crypto.randomUUID();
                    setSelected((s) =>
                      e.target.checked ? [...s, item.id] : s.filter((id) => id !== item.id),
                    );
                  }}
                />{" "}
                {item.name} · {size(item.bytes)} · {date(item.createdAt)}
              </label>
            ))}
            <div className="flex flex-wrap justify-end gap-2">
              <Button variant="outline" onClick={() => setDialog(null)}>
                {t("Đóng", "Close")}
              </Button>
              <Button disabled={busy || !selected.length} onClick={() => void clean()}>
                {t("Dọn", "Clean")} {selected.length} ·{" "}
                {size(
                  cleanup?.items.some((item) => selected.includes(item.id) && item.bytes === null)
                    ? null
                    : cleanup?.items
                        .filter((item) => selected.includes(item.id))
                        .reduce((sum, item) => sum + (item.bytes ?? 0), 0),
                )}
              </Button>
            </div>
          </div>
        )}
        {dialog === "logs" && (
          <div className="flex justify-end">
            <Button
              variant="outline"
              onClick={() => {
                logRequestRef.current++;
                setDialog(null);
              }}
            >
              {t("Đóng", "Close")}
            </Button>
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}
