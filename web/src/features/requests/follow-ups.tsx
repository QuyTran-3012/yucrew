"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useWritable } from "@/components/async-state";
import { StatusBadge } from "@/components/status-badge";
import { Button } from "@/components/ui/button";
import { useLocale } from "@/lib/i18n/provider";
import { useCommandIntent, useStudio } from "@/lib/studio-provider";
import type { FollowUps as Data, FollowUpWrite } from "@/lib/studio-client";

export function FollowUps(props: { projectId: string; requestId: string; etag: string }) {
  return <FollowUpView key={`${props.projectId}:${props.requestId}`} {...props} />;
}
function FollowUpView({
  projectId,
  requestId,
  etag,
}: {
  projectId: string;
  requestId: string;
  etag: string;
}) {
  const { client } = useStudio();
  const { locale } = useLocale();
  const [data, setData] = useState<Data | null>(null);
  const [error, setError] = useState(false);
  useEffect(() => {
    let live = true;
    if (client)
      void client.followUps(projectId, requestId).then(
        (v) => {
          if (live) setData(v);
        },
        () => {
          if (live) setError(true);
        },
      );
    return () => {
      live = false;
    };
  }, [client, projectId, requestId]);
  if (error)
    return <p role="alert">{locale === "vi" ? "Không tải được góp ý." : "Could not load review remarks."}</p>;
  if (!data?.items.length) return null;
  return (
    <section className="rounded-xl border border-border bg-card p-4 space-y-3">
      <h2 className="font-semibold">{locale === "vi" ? "Góp ý tiếp theo" : "Review follow-ups"}</h2>
      <p>{locale === "vi" ? "Bản nháp không tự bắt đầu." : "A draft does not start by itself."}</p>
      {data.items.map((item) => (
        <Remark key={item.key} item={item} projectId={projectId} requestId={requestId} etag={etag} />
      ))}
    </section>
  );
}
function Remark({
  item,
  projectId,
  requestId,
  etag,
}: {
  item: Data["items"][number];
  projectId: string;
  requestId: string;
  etag: string;
}) {
  const { client, refresh } = useStudio();
  const writable = useWritable();
  const { locale } = useLocale();
  const [created, setCreated] = useState(item.created);
  const lock = useRef(false);
  const link = useRef<HTMLAnchorElement>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const send = useCallback((input: FollowUpWrite) => client!.createFollowUp(input), [client]);
  const command = useCommandIntent<FollowUpWrite, NonNullable<typeof item.created>>(send);
  async function create() {
    if (!client || !writable || lock.current) return;
    lock.current = true;
    setBusy(true);
    setError("");
    try {
      const result = await command({ projectId, requestId, etag, key: item.key });
      if (result.kind === "recorded") {
        setCreated(result.value);
        await refresh();
        queueMicrotask(() => link.current?.focus());
      } else setError(result.kind === "pending" ? "unknown" : "refused");
    } catch {
      setError("unknown");
    } finally {
      lock.current = false;
      setBusy(false);
    }
  }
  const vi = locale === "vi";
  return (
    <div className="space-y-2">
      <p className="font-medium whitespace-pre-wrap">{item.title}</p>
      <p className="whitespace-pre-wrap">{item.why}</p>
      {created ? (
        <p>
          <Link
            ref={link}
            className="text-link underline"
            href={`/requests/${encodeURIComponent(created.key)}`}
          >
            {created.key}
          </Link>{" "}
          <StatusBadge code={created.status} />
        </p>
      ) : (
        <Button disabled={!writable || busy} onClick={() => void create()}>
          {error === "unknown"
            ? vi
              ? "Thử lại cùng lệnh"
              : "Retry same command"
            : vi
              ? "Tạo bản nháp"
              : "Create draft"}
        </Button>
      )}
      {error && (
        <p role="alert">
          {error === "unknown"
            ? vi
              ? "Chưa rõ kết quả."
              : "The outcome is unknown."
            : vi
              ? "Không tạo được bản nháp."
              : "Could not create draft."}
        </p>
      )}
    </div>
  );
}
