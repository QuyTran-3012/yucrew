"use client";

import Link from "next/link";
import { useCallback, useState } from "react";
import { Button } from "@/components/ui/button";
import { useWritable } from "@/components/async-state";
import { useLocale } from "@/lib/i18n/provider";
import { useCommandIntent, useStudio } from "@/lib/studio-provider";
import type { RequestView, Versioned } from "@/lib/studio-client";
import { messages } from "./messages";

export function LibraryRestart({ request }: { request: RequestView }) {
  const { locale } = useLocale();
  const m = messages[locale];
  const { client } = useStudio();
  const writable = useWritable();
  const [pending, setPending] = useState(false);
  const [key, setKey] = useState<string | null>(null);
  const [error, setError] = useState(false);
  const send = useCallback(
    (input: Versioned & { requestId: string }) => {
      if (!client) throw new Error("client_unavailable");
      return client.recreateWithLibrary(input);
    },
    [client],
  );
  const recreate = useCommandIntent<Versioned & { requestId: string }, { key: string }>(send);
  const recreatedKey = key ?? request.outsideStackChoice?.recreated_key;
  if (request.outsideStackChoice?.choice !== "wait" || request.data.status !== "cancelled") return null;
  return (
    <section className="space-y-3 rounded-xl border border-border p-4">
      <p>{m.stopped}</p>
      <Button
        disabled={!writable || !request.canImportLibrary || pending || !!recreatedKey}
        onClick={async () => {
          setPending(true);
          setError(false);
          try {
            const result = await recreate({
              projectId: request.data.project_id,
              requestId: request.data.request_id,
              revision: request.revision,
              etag: request.etag,
            });
            if (result.kind === "recorded") setKey(result.value.key);
            else setError(true);
          } catch {
            setError(true);
          } finally {
            setPending(false);
          }
        }}
      >
        {m.recreate}
      </Button>
      {!request.canImportLibrary && <p className="text-sm text-warning-foreground">{m.libraryLocked}</p>}
      {error && (
        <p role="alert">
          {locale === "vi"
            ? "Chưa tạo lại được. Cần kích hoạt Library mới rồi thử lại."
            : "Could not recreate. Activate a newer Library and try again."}
        </p>
      )}
      {recreatedKey && <Link href={`/requests/${recreatedKey}`}>{m.openRecreated}</Link>}
    </section>
  );
}
