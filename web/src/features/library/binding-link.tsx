"use client";
import Link from "next/link";
import { useEffect, useState } from "react";
import { useStudio } from "@/lib/studio-provider";
import { useLocale } from "@/lib/i18n/provider";
import { bindingMessages } from "./binding-messages";

export function BindingLink({ projectId }: { projectId: string }) {
  const { client } = useStudio();
  const { locale } = useLocale();
  const [result, setResult] = useState<{ projectId: string; client: typeof client; waiting: boolean } | null>(
    null,
  );
  useEffect(() => {
    if (!client) return;
    let live = true;
    void client.projectLibrary(projectId).then(
      (answer) => {
        if (live && answer.kind === "done")
          setResult({
            projectId,
            client,
            waiting: !!answer.value.value.proposal && !answer.value.value.binding,
          });
      },
      () => undefined,
    );
    return () => {
      live = false;
    };
  }, [client, projectId]);
  if (result?.projectId !== projectId || result.client !== client) return null;
  const m = bindingMessages[locale];
  return (
    <div className="space-y-1 text-sm">
      <Link className="underline" href={`/projects/${encodeURIComponent(projectId)}/library`}>
        {m.projectLink}
      </Link>
      {result.waiting && <p>{m.waiting}</p>}
    </div>
  );
}
