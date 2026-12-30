"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useWritable } from "@/components/async-state";
import { StatusBadge } from "@/components/status-badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { useLocale } from "@/lib/i18n/provider";
import { useCommandIntent, useStudio } from "@/lib/studio-provider";
import type {
  Dependencies as Data,
  DependencyWrite,
  DependencyResult,
  RequestView,
} from "@/lib/studio-client";

export function Dependencies(props: {
  projectId: string;
  requestId: string;
  etag: string;
  requests: RequestView[];
}) {
  return <DependencyView key={`${props.projectId}:${props.requestId}`} {...props} />;
}
function DependencyView({
  projectId,
  requestId,
  etag,
  requests,
}: {
  projectId: string;
  requestId: string;
  etag: string;
  requests: RequestView[];
}) {
  const { client, refresh } = useStudio();
  const writable = useWritable();
  const { locale } = useLocale();
  const vi = locale === "vi";
  const [data, setData] = useState<Data | null>(null);
  const [error, setError] = useState("");
  const [open, setOpen] = useState(false);
  const [chosen, setChosen] = useState<string[]>([]);
  const [currentEtag, setCurrentEtag] = useState(etag);
  const [busy, setBusy] = useState(false);
  const [unknown, setUnknown] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    let live = true;
    // While the dialog is open the revision it was opened with stays, so that a change made
    // elsewhere is refused on save instead of overwritten.
    if (client && !open)
      void client.dependencies(projectId, requestId).then(
        (v) => {
          if (live) {
            setData(v);
            setCurrentEtag(etag);
          }
        },
        () => {
          if (live) setError("load");
        },
      );
    return () => {
      live = false;
    };
  }, [client, projectId, requestId, etag, open]);
  const send = useCallback((input: DependencyWrite) => client!.replaceDependencies(input), [client]);
  const command = useCommandIntent<
    DependencyWrite,
    { requestId: string; revision: number },
    DependencyResult
  >(send);
  const messages: Record<string, string> = vi
    ? {
        dependency_cycle: "Phụ thuộc tạo vòng lặp.",
        dependency_locked: "Request đã bắt đầu, không thể sửa.",
        dependency_closed: "Request cần trước đã đóng.",
        dependency_limit: "Tối đa 20 phụ thuộc.",
        dependency_self: "Không thể tự phụ thuộc.",
        dependency_unknown: "Không tìm thấy request cần trước.",
        stale: "Dữ liệu đã đổi. Xem lại và lưu lần nữa.",
        unknown: "Chưa rõ kết quả. Thử lại cùng lệnh.",
        load: "Không tải được phụ thuộc.",
        refused: "Không thể lưu phụ thuộc.",
      }
    : {
        dependency_cycle: "Dependencies would form a cycle.",
        dependency_locked: "This request has started and cannot be edited.",
        dependency_closed: "A required request is closed.",
        dependency_limit: "At most 20 dependencies are allowed.",
        dependency_self: "A request cannot depend on itself.",
        dependency_unknown: "A required request was not found.",
        stale: "Dependencies changed. Review and save again.",
        unknown: "The outcome is unknown. Retry the same command.",
        load: "Could not load dependencies.",
        refused: "Could not save dependencies.",
      };
  async function save() {
    if (!client || !data || !writable || busy) return;
    setBusy(true);
    setError("");
    try {
      const result = await command({
        projectId,
        requestId,
        etag: currentEtag,
        seenRevision: data.revision,
        needs: chosen,
      });
      if (result.kind === "recorded") {
        setUnknown(false);
        setData(await client.dependencies(projectId, requestId));
        await refresh();
        setOpen(false);
        queueMicrotask(() => trigger.current?.focus());
      } else if (result.kind === "stale") {
        setUnknown(false);
        const [next, snapshot] = await Promise.all([
          client.dependencies(projectId, requestId),
          client.snapshot(projectId),
        ]);
        setData(next);
        setCurrentEtag(snapshot.requests.find((r) => r.data.request_id === requestId)?.etag ?? currentEtag);
        setError("stale");
      } else if (result.kind === "pending") {
        setUnknown(true);
        setError("unknown");
      } else {
        setUnknown(false);
        setError(result.kind === "blocked" ? (result.reasons[0] ?? "refused") : "refused");
      }
    } catch {
      setUnknown(true);
      setError("unknown");
    } finally {
      setBusy(false);
    }
  }
  function close(value: boolean) {
    if (!value && busy) return;
    setOpen(value);
    if (!value) queueMicrotask(() => trigger.current?.focus());
    else if (data && !unknown) {
      setChosen(data.needs.map((r) => r.id));
      setError("");
    }
  }
  const candidates = requests.filter((r) => r.data.request_id !== requestId && r.data.status !== "cancelled");
  return (
    <section className="rounded-xl border border-border bg-card p-4 space-y-3">
      <h2 className="font-semibold">{vi ? "Quan hệ phụ thuộc" : "Dependencies"}</h2>
      {error && <p role="alert">{messages[error] ?? messages.refused}</p>}
      {data && (
        <>
          <h3>{vi ? "Chờ" : "Waits for"}</h3>
          {data.needs.length === 0 && <p>{vi ? "Không có" : "None"}</p>}
          <ul>
            {data.needs.map((r) => (
              <li key={r.id}>
                <Link href={`/requests/${encodeURIComponent(r.key)}`} className="text-link underline">
                  {r.key} · {r.title}
                </Link>{" "}
                <StatusBadge code={r.status} /> ·{" "}
                {r.satisfied ? (vi ? "Đã đáp ứng" : "Satisfied") : vi ? "Chưa đáp ứng" : "Not satisfied"}
              </li>
            ))}
          </ul>
          <h3>{vi ? "Request khác đang chờ" : "Needed by"}</h3>
          {data.neededBy.length === 0 && <p>{vi ? "Không có" : "None"}</p>}
          <ul>
            {data.neededBy.map((r) => (
              <li key={r.id}>
                <Link href={`/requests/${encodeURIComponent(r.key)}`} className="text-link underline">
                  {r.key} · {r.title}
                </Link>{" "}
                <StatusBadge code={r.status} />
              </li>
            ))}
          </ul>
          {data.editable ? (
            <Button ref={trigger} disabled={!writable} onClick={() => close(true)}>
              {vi ? "Sửa" : "Edit"}
            </Button>
          ) : (
            <p>
              {vi
                ? "Chỉ sửa được trước khi request bắt đầu."
                : "Dependencies can only be edited before the request starts."}
            </p>
          )}
        </>
      )}
      <Dialog open={open} onOpenChange={close}>
        <DialogContent>
          <DialogTitle>{vi ? "Chọn request cần trước" : "Choose required requests"}</DialogTitle>
          <DialogDescription>
            {vi ? "Chọn tối đa 20 request." : "Choose up to 20 requests."}
          </DialogDescription>
          <ul className="max-h-80 overflow-y-auto">
            {candidates.map((r) => (
              <li key={r.data.request_id}>
                <label>
                  <Checkbox
                    disabled={busy || unknown || (!chosen.includes(r.data.request_id) && chosen.length >= 20)}
                    checked={chosen.includes(r.data.request_id)}
                    onChange={(event) =>
                      setChosen(
                        event.target.checked
                          ? [...chosen, r.data.request_id]
                          : chosen.filter((id) => id !== r.data.request_id),
                      )
                    }
                  />{" "}
                  {r.data.key} · {r.title}
                </label>
              </li>
            ))}
          </ul>
          {error && <p role="alert">{messages[error] ?? messages.refused}</p>}
          <Button disabled={!writable || busy} onClick={() => void save()}>
            {unknown ? (vi ? "Thử lại cùng lệnh" : "Retry same command") : vi ? "Lưu" : "Save"}
          </Button>
        </DialogContent>
      </Dialog>
    </section>
  );
}
