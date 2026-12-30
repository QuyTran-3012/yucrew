import { Input } from "@/components/ui/input";
import { useCallback, useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { useStudio } from "@/lib/studio-provider";
import { useLocale } from "@/lib/i18n/provider";
import type { AskSchedule } from "@/lib/ask-manager";

type Saved = { value: AskSchedule; etag: string | null };
const time = (minute: number) =>
  `${String(Math.floor(minute / 60)).padStart(2, "0")}:${String(minute % 60).padStart(2, "0")}`;
export function ReportSchedule({ project }: { project: string | null }) {
  const { client } = useStudio();
  const { locale } = useLocale();
  const vi = locale === "vi";
  const [saved, setSaved] = useState<Saved | null>(null);
  const [clock, setClock] = useState("08:00");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [retry, setRetry] = useState<(() => void) | null>(null);
  const [tomorrow, setTomorrow] = useState(false);
  const load = useCallback(async () => {
    setSaved(null);
    try {
      if (!client) throw new Error();
      const result = await client.askSchedule(project);
      setSaved(result);
      setClock(time(result.value.minuteOfDay));
      setError(null);
    } catch {
      setError(vi ? "Không tải được lịch." : "Could not load schedule.");
    }
  }, [client, project, vi]);
  useEffect(() => {
    let active = true;
    queueMicrotask(() => {
      if (active) void load();
    });
    return () => {
      active = false;
    };
  }, [load]);
  async function save(enabled: boolean, minuteOfDay: number, key = crypto.randomUUID()) {
    if (!client || !saved || busy) return;
    setBusy(true);
    setError(null);
    setRetry(null);
    const input = {
      projectId: project,
      enabled,
      minuteOfDay,
      language: locale,
      revision: saved.value.revision,
      etag: saved.etag,
      key,
    };
    try {
      const result = await client.saveAskSchedule(input);
      if (result.kind === "recorded") {
        setSaved({
          value: { ...saved.value, enabled, minuteOfDay, language: locale, revision: result.value.revision },
          etag: saved.etag,
        });
        if (enabled && !saved.value.enabled) {
          const current = new Intl.DateTimeFormat("en-GB", {
            timeZone: saved.value.timezone,
            hour: "2-digit",
            minute: "2-digit",
            hourCycle: "h23",
          }).format(new Date());
          setTomorrow(current >= time(minuteOfDay));
        } else setTomorrow(false);
        const fresh = await client.askSchedule(project);
        setSaved(fresh);
        setClock(time(fresh.value.minuteOfDay));
      } else if (result.kind === "stale") {
        await load();
        setError(vi ? "Đã thay đổi ở nơi khác." : "Changed elsewhere");
      } else if (result.kind === "result_unknown") {
        setError(vi ? "Chưa rõ kết quả." : "Result unknown.");
        setRetry(() => () => void save(enabled, minuteOfDay, key));
      } else setError(vi ? "Không lưu được lịch." : "Could not save schedule.");
    } catch {
      setError(vi ? "Chưa rõ kết quả." : "Result unknown.");
      setRetry(() => () => void save(enabled, minuteOfDay, key));
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="grid gap-2 rounded-md border border-border p-3">
      {saved ? (
        <>
          <button
            type="button"
            role="switch"
            aria-checked={saved.value.enabled}
            disabled={busy}
            onClick={() => void save(!saved.value.enabled, saved.value.minuteOfDay)}
            className="flex min-h-8 items-center gap-2 text-left font-medium disabled:opacity-50"
          >
            <span
              aria-hidden="true"
              className={`flex h-[22px] w-[38px] shrink-0 items-center rounded-full border p-0.5 ${saved.value.enabled ? "justify-end border-primary bg-primary" : "border-input"}`}
            >
              <span
                className={`size-4 rounded-full ${saved.value.enabled ? "bg-primary-foreground" : "bg-muted-foreground"}`}
              />
            </span>
            {vi ? "Tạo báo cáo ngày mỗi sáng" : "Create a daily report every morning"}
          </button>
          <label className="flex items-center gap-2">
            {vi ? "Giờ" : "Time"}{" "}
            <Input
              type="time"

              value={clock}
              disabled={busy}
              onChange={(e) => setClock(e.target.value)}
            />
          </label>
          <Button
            variant="outline"
            size="sm"
            disabled={busy || !clock || clock === time(saved.value.minuteOfDay)}
            onClick={() => {
              const [h, m] = clock.split(":").map(Number);
              void save(saved.value.enabled, h * 60 + m);
            }}
          >
            {vi ? "Lưu giờ" : "Save time"}
          </Button>
          <small>
            {saved.value.enabled
              ? vi
                ? `Đang bật. Chạy lúc ${time(saved.value.minuteOfDay)} (${saved.value.timezone}) và tính vào hạn mức chat trong ngày.`
                : `On. Runs at ${time(saved.value.minuteOfDay)} (${saved.value.timezone}) and uses today's chat limit.`
              : vi
                ? "Đang tắt. Bạn không hỏi thì không tốn token."
                : "Off. No tokens are used until you ask."}
          </small>
          {tomorrow && (
            <small>
              {vi
                ? `Báo cáo đầu tiên vào ngày mai lúc ${time(saved.value.minuteOfDay)} (${saved.value.timezone}).`
                : `The first report comes tomorrow at ${time(saved.value.minuteOfDay)} (${saved.value.timezone}).`}
            </small>
          )}
        </>
      ) : (
        !error && <p role="status">{vi ? "Đang tải…" : "Loading…"}</p>
      )}
      {error && (
        <div role="alert">
          {error}{" "}
          <Button variant="outline" size="sm" onClick={() => (retry ? retry() : void load())}>
            {vi ? "Thử lại" : "Try again"}
          </Button>
        </div>
      )}
    </div>
  );
}
