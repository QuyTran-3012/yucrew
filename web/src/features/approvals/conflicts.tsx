"use client";
import { useEffect, useState } from "react";
import Link from "next/link";
import { StatusBadge } from "@/components/status-badge";
import { useLocale } from "@/lib/i18n/provider";
import { useStudio } from "@/lib/studio-provider";
import type { Conflicts as ConflictData } from "@/lib/studio-client";

export function Conflicts(props: { projectId: string; requestId: string }) {
  return <ConflictView key={`${props.projectId}:${props.requestId}`} {...props} />;
}
function ConflictView({ projectId, requestId }: { projectId: string; requestId: string }) {
  const { client } = useStudio();
  const { locale } = useLocale();
  const [value, setValue] = useState<ConflictData | "error" | null>(null);
  useEffect(() => {
    let live = true;
    if (client)
      void client.conflicts(projectId, requestId).then(
        (data) => {
          if (live) setValue(data);
        },
        () => {
          if (live) setValue("error");
        },
      );
    return () => {
      live = false;
    };
  }, [client, projectId, requestId]);
  if (value === "error")
    return <p role="alert">{locale === "vi" ? "Không kiểm tra được xung đột." : "Conflict check failed."}</p>;
  if (!value?.items.length) return null;
  const vi = locale === "vi";
  const kinds: Record<string, string> = vi
    ? { migration: "migration", dependencies: "thư viện", tooling: "cấu hình công cụ" }
    : { migration: "migration", dependencies: "libraries", tooling: "tool configuration" };
  return (
    <section className="rounded-xl border border-warning p-4 space-y-3">
      <h2 className="font-semibold">{vi ? "Cảnh báo xung đột có thể xảy ra" : "Possible conflicts"}</h2>
      {value.items.map((item) => (
        <div key={item.id} className="space-y-2">
          <Link className="text-link underline" href={`/requests/${encodeURIComponent(item.key)}`}>
            {item.key} · {item.title}
          </Link>{" "}
          <StatusBadge code={item.status} />
          <ul>
            {item.files.slice(0, 5).map(([a, b], index) => (
              <li key={index}>{a === b ? a : `${a} · ${b}`}</li>
            ))}
          </ul>
          {item.filesCount > Math.min(item.files.length, 5) && (
            <p>
              {vi
                ? `và ${item.filesCount - Math.min(item.files.length, 5)} mục khác`
                : `and ${item.filesCount - Math.min(item.files.length, 5)} more`}
            </p>
          )}
          {item.shared.length > 0 && <p>{item.shared.map((kind) => kinds[kind] ?? kind).join(", ")}</p>}
          <p>
            {item.dependsOn === null
              ? vi
                ? "Chưa đặt thứ tự."
                : "No order set."
              : item.dependsOn === "other"
                ? vi
                  ? "Request này chờ request kia."
                  : "This request waits for the other."
                : vi
                  ? "Request kia chờ request này."
                  : "The other request waits for this one."}
          </p>
        </div>
      ))}
    </section>
  );
}
