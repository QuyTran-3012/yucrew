"use client";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useId, useRef, useState } from "react";
import { useWritable } from "@/components/async-state";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { SimulatedAction } from "@/components/simulated-badge";
import { useT } from "@/lib/i18n/provider";
import type { MessageKey } from "@/lib/i18n/en";
import { en } from "./messages";
import { useCommandIntent, useStudio } from "@/lib/studio-provider";
import type { CommandResult, RepositoryView, WriteKey } from "@/lib/studio-client";

type Result = CommandResult<{ key: string }>;
export function RecordCurrentState({ repository }: { repository: RepositoryView }) {
  const { client } = useStudio();
  const t = useT();
  const router = useRouter();
  const writable = useWritable() && repository.canWrite === true;
  const helpId = useId();
  const busy = useRef(false);
  const [pending, setPending] = useState(false);
  const [result, setResult] = useState<Result | "unknown" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const send = useCallback(
    (input: WriteKey) => {
      if (!client) throw new Error("client_unavailable");
      return client.recordCurrentState(input);
    },
    [client],
  );
  const create = useCommandIntent<WriteKey, { key: string }>(send);
  function reason(code: string) {
    const key = `repositories.reason.${code}`;
    return Object.hasOwn(en, key) ? t(key as MessageKey) : t("repositories.currentState.refused");
  }
  async function record() {
    if (busy.current || !writable || !client) return;
    busy.current = true;
    setPending(true);
    setError(null);
    let recorded = false;
    try {
      const next =
        result && result !== "unknown" && result.kind === "pending"
          ? await client.getCommandStatus(result.statusUrl)
          : await create({ projectId: repository.data.project_id });
      if (next.kind === "recorded") {
        if (!("key" in next.value)) throw new Error("response_lost");
        recorded = true;
        setResult({ kind: "recorded", value: next.value });
        router.push(
          `/requests/${encodeURIComponent(next.value.key)}?project=${encodeURIComponent(repository.data.project_id)}`,
        );
      } else setResult(next);
    } catch (failure) {
      const code = failure instanceof Error ? failure.message : "response_lost";
      const refusal = [
        "owner_required",
        "unauthorized",
        "password_required",
        "invalid_origin",
        "invalid_request",
        "body_too_large",
        "invalid_host",
      ];
      if (refusal.includes(code)) {
        setResult(null);
        setError(code);
      } else setResult("unknown");
    } finally {
      if (!recorded) busy.current = false;
      setPending(false);
    }
  }
  return (
    <Card className="min-w-0 space-y-4 rounded-[14px] p-5">
      <h2 className="text-base font-semibold">{t("repositories.currentState.title")}</h2>
      <div id={helpId} className="space-y-2 text-sm text-muted-foreground">
        <p>{t("repositories.currentState.help")}</p>
        <ul className="list-inside list-disc font-mono text-xs wrap-anywhere">
          <li>docs/architecture/current-state.md</li>
          <li>docs/design-system.md</li>
        </ul>
        <p>{t("repositories.currentState.preserve")}</p>
      </div>
      <div className="flex flex-wrap items-center gap-3">
        <Button
          aria-describedby={helpId}
          disabled={!writable || pending || (result !== "unknown" && result?.kind === "recorded")}
          onClick={() => void record()}
        >
          {t(
            pending
              ? "repositories.busy"
              : result === "unknown"
                ? "repositories.retrySameKey"
                : result?.kind === "pending"
                  ? "requests.follow"
                  : "repositories.currentState.title",
          )}
        </Button>
        <SimulatedAction />
      </div>
      <div role="status" className="space-y-2 text-sm wrap-anywhere">
        {error && <p>{reason(error)}</p>}
        {result === "unknown" ? (
          <p>{t("repositories.unknown")}</p>
        ) : result?.kind === "blocked" ? (
          result.reasons.map((code) => <p key={code}>{reason(code)}</p>)
        ) : result?.kind === "recorded" ? (
          <Link
            className="text-link underline"
            href={`/requests/${encodeURIComponent(result.value.key)}?project=${encodeURIComponent(repository.data.project_id)}`}
          >
            {result.value.key}
          </Link>
        ) : (
          result && (
            <p>
              {t(
                result.kind === "pending"
                  ? "repositories.pending"
                  : result.kind === "conflict"
                    ? "requests.conflict"
                    : result.kind === "stale"
                      ? "requests.stale"
                      : "requests.precondition",
              )}
            </p>
          )
        )}
      </div>
    </Card>
  );
}
