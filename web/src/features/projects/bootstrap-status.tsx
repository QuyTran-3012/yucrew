"use client";
import { useEffect, useRef } from "react";
import { CircleAlert, CircleCheck, Clock, LoaderCircle } from "lucide-react";
import { Card } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { useLocale } from "@/lib/i18n/provider";
import { BindingLink } from "@/features/library/binding-link";
import { BootstrapSteps } from "./bootstrap-steps";
import { statusMessages, stopMessages } from "./messages";
import { useBootstrapPath } from "./use-bootstrap-path";
export { operationMessages, stopMessages } from "./messages";

const icons = { agreed: Clock, active: LoaderCircle, done: CircleCheck, stopped: CircleAlert };

export function BootstrapStatus({ id, onStart }: { id: string; onStart: () => void }) {
  const { locale } = useLocale();
  const t = statusMessages[locale];
  const path = useBootstrapPath(id);
  const { data, error } = path;
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    heading.current?.focus();
  }, []);
  const Icon = data ? icons[data.intent.status] : null;
  const stop = data?.intent.stopCode;
  return (
    <Card className="space-y-4 break-words" aria-live="polite">
      <div className="flex flex-wrap items-center gap-3">
        <h2 ref={heading} tabIndex={-1} className="text-lg font-semibold">
          {t.title}
        </h2>
        {data && Icon && (
          <Badge data-testid="intent-status">
            <Icon className="mr-1 h-3 w-3" aria-hidden="true" />
            {t[data.intent.status]}
          </Badge>
        )}
      </div>
      {error && <p role="alert">{t[error]}</p>}
      {stop && (
        <div role="alert" className="flex gap-2 rounded-md border border-warning bg-warning-surface p-4">
          <CircleAlert className="h-5 w-5 shrink-0" aria-hidden="true" />
          {stopMessages[locale][stop as keyof typeof stopMessages.en] ?? t.fallback}
        </div>
      )}
      {data && <BootstrapSteps {...path} data={data} />}
      {data?.intent.projectId && <BindingLink projectId={data.intent.projectId} />}
      <Button variant="outline" onClick={onStart}>
        {t.start}
      </Button>
    </Card>
  );
}
