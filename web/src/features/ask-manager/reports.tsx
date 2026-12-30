import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Select, SelectField } from "@/components/ui/select";
import { useStudio } from "@/lib/studio-provider";
import { useLocale } from "@/lib/i18n/provider";
import type { RequestView } from "@/lib/studio-client";
import { ReportSchedule } from "./report-schedule";
export function Reports({
  project,
  ready,
  create,
}: {
  project: string | null;
  ready: boolean;
  create(kind: "day" | "week" | "request", requestKey: string | null): void;
}) {
  const { client } = useStudio();
  const { locale } = useLocale();
  const vi = locale === "vi";
  const [requests, setRequests] = useState<RequestView[] | null>(null);
  const [selected, setSelected] = useState("");
  const [error, setError] = useState(false);
  const [version, setVersion] = useState(0);
  useEffect(() => {
    let active = true;
    queueMicrotask(() => {
      setRequests(null);
      setSelected("");
      setError(false);
      if (!project || !client) return;
      void client
        .snapshot(project)
        .then((s) => {
          if (!active) return;
          const list = [...s.requests].sort((a, b) => b.createdAt.localeCompare(a.createdAt));
          setRequests(list);
          setSelected(list[0]?.data.key ?? "");
        })
        .catch(() => {
          if (active) setError(true);
        });
    });
    return () => {
      active = false;
    };
  }, [project, client, version]);
  return (
    <div className="grid gap-4">
      <h3 className="font-semibold">{vi ? "Tạo báo cáo" : "Create a report"}</h3>
      <div className="flex gap-2">
        <Button variant="outline" size="sm" disabled={!ready} onClick={() => create("day", null)}>
          {vi ? "Báo cáo ngày" : "Daily report"}
        </Button>
        <Button variant="outline" size="sm" disabled={!ready} onClick={() => create("week", null)}>
          {vi ? "Báo cáo tuần" : "Weekly report"}
        </Button>
      </div>
      <SelectField label={vi ? "Một request" : "One request"} layout="stacked">
        <Select
          value={selected}
          disabled={!project || !requests?.length}
          onChange={(e) => setSelected(e.target.value)}
        >
          {!project ? (
            <option value="">{vi ? "Chọn dự án trước" : "Choose a project first"}</option>
          ) : !requests?.length ? (
            <option value="">
              {error
                ? vi
                  ? "Không tải được"
                  : "Could not load"
                : requests
                  ? vi
                    ? "Chưa có số liệu"
                    : "No data"
                  : vi
                    ? "Đang tải…"
                    : "Loading…"}
            </option>
          ) : (
            requests.map((r) => (
              <option key={r.data.key} value={r.data.key}>
                {r.data.key} · {r.title}
              </option>
            ))
          )}
        </Select>
      </SelectField>
      {error && (
        <div role="alert">
          {vi ? "Không tải được request." : "Could not load requests."}{" "}
          <Button variant="outline" size="sm" onClick={() => setVersion((v) => v + 1)}>
            {vi ? "Thử lại" : "Try again"}
          </Button>
        </div>
      )}
      <div>
        <Button
          variant="outline"
          size="sm"
          disabled={!ready || !selected}
          onClick={() => create("request", selected)}
        >
          {vi ? "Tạo báo cáo request" : "Create request report"}
        </Button>
      </div>
      <ReportSchedule key={project ?? "all"} project={project} />
    </div>
  );
}
