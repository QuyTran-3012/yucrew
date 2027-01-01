"use client";
import { RadioCard } from "@/components/radio-card";
import { GitHubTokenPanel } from "../repositories/github-token-panel";

import { Select, SelectField } from "@/components/ui/select";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { Circle, CircleAlert, CircleCheck, ExternalLink, LoaderCircle } from "lucide-react";
import { Button } from "@/components/ui/button";
import { CopyButton } from "@/components/copy-button";
import { Input } from "@/components/ui/input";
import { useLocale } from "@/lib/i18n/provider";
import { operationMessages, repositoryMessages } from "./messages";
import { pathMessages, refusalMessages } from "./link-messages";
import type { useBootstrapPath, PathState } from "./use-bootstrap-path";

type State = "waiting" | "running" | "done" | "attention";
type Path = ReturnType<typeof useBootstrapPath> & { data: PathState };
const icons = { waiting: Circle, running: LoaderCircle, done: CircleCheck, attention: CircleAlert };

function operationState(data: PathState, code: string): State {
  const status = data.intent.operations.find((op) => op.code === code)?.status;
  if (status === "confirmed") return "done";
  if (data.intent.status === "stopped") return "attention";
  return status ? "running" : "waiting";
}

function connectionState({ intent, repository }: PathState): State {
  if (!intent.projectId) return "waiting";
  if (intent.repository === "ready") return "done";
  if (intent.repository === "checking" && repository?.status !== "registered") return "running";
  return "attention";
}

export function BootstrapSteps({ data, refused, busy, moved, run, refresh }: Path) {
  const { locale } = useLocale();
  const t = pathMessages[locale];
  const { intent, repository, profiles, requestKey } = data;
  const [name, setName] = useState<string | null>(null);
  const [chosen, setChosen] = useState("");
  const [designChoice, setDesignChoice] = useState<"auto" | "skip">("auto");
  const list = useRef<HTMLOListElement>(null);
  const profile = profiles.includes(chosen) ? chosen : (profiles[0] ?? "");

  const operations = ["create_repository", "create_seed"].map((code) => operationState(data, code));
  const project: State = intent.projectId ? "done" : intent.status === "done" ? "attention" : "waiting";
  const connection = connectionState(data);
  const movedBase = intent.baseMatchesSeed === false;
  const request: State = intent.requestId ? "done" : connection === "done" ? "attention" : "waiting";
  const states = [...operations, project, connection, request];
  const current = states.findIndex((state) => state !== "done");

  useEffect(() => {
    if (!moved) return;
    const items = list.current!.children;
    (items[current < 0 ? items.length - 1 : current] as HTMLElement).focus();
    // Chỉ chuyển tiêu điểm sau một lệnh, không phải mỗi lần trạng thái đổi.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [moved]);

  const action = (label: string, onClick: () => void) => (
    <Button
      data-primary
      aria-disabled={busy}
      className="max-w-full h-auto whitespace-normal py-2 aria-disabled:opacity-50"
      onClick={onClick}
    >
      {label}
    </Button>
  );
  const again = (
    <Button variant="outline" onClick={refresh}>
      {t.checkAgain}
    </Button>
  );
  const note = (text: string) => <p className="text-sm text-muted-foreground">{text}</p>;
  const operationDetail = (code: string) =>
    note(operationMessages[locale][intent.operations.find((op) => op.code === code)?.status ?? "notStarted"]);

  const commands = {
    registered: ["clone", t.clone],
    permission_denied: ["check-access", t.checkAccess],
    clone_failed: ["clone", t.retryClone],
    sync_failed: ["sync", t.retrySync],
    disabled: ["enable", t.enable],
  } as const;
  function connectionDetail(): ReactNode {
    if (!intent.projectId) return note(t.connectionLater);
    if (intent.repository === "ready") return note(t.ready);
    const page = (
      <a
        className="underline"
        href={`/workspace/repositories?project=${encodeURIComponent(intent.projectId)}`}
      >
        {t.repositoryPage}
      </a>
    );
    if (intent.repository === "none")
      return profiles.length ? (
        <>
          <SelectField label={t.profile} layout="stacked">
            <Select className="w-full" value={profile} onChange={(e) => setChosen(e.target.value)}>
              {profiles.map((ref) => (
                <option key={ref}>{ref}</option>
              ))}
            </Select>
          </SelectField>
          <GitHubTokenPanel
            projectId={intent.projectId}
            repositoryUrl={intent.repositoryUrl ?? ""}
            profileRef={profile}
            onSaved={refresh}
          />
          {action(t.connect, () => void run({ kind: "connect", profileRef: profile }))}
        </>
      ) : (
        <>
          <p>{t.noProfile}</p>
          <GitHubTokenPanel
            projectId={intent.projectId}
            repositoryUrl={intent.repositoryUrl ?? ""}
            onSaved={refresh}
          />
          {again}
        </>
      );
    const status = repository?.status ?? "checking";
    if (status === "checking" || status === "cloning" || status === "syncing") return note(t[status]);
    if (status === "ready") return note(t.ready);
    const command = status === "archived" ? null : commands[status];
    return (
      <>
        <p>{t[status]}</p>
        <div className="flex flex-wrap items-center gap-3">
          {command && action(command[1], () => void run({ kind: "repository", action: command[0] }))}
          {again}
          {page}
        </div>
      </>
    );
  }

  function requestDetail(): ReactNode {
    if (intent.requestId) {
      const project = encodeURIComponent(intent.projectId!);
      const href = requestKey
        ? `/requests/${encodeURIComponent(requestKey)}?project=${project}`
        : `/requests?project=${project}`;
      return (
        <>
          {note(t.opened)}
          {/* Tải lại cả trang để danh sách project có project mới. */}
          <a className="underline" href={href}>
            {t.link} {requestKey}
          </a>
        </>
      );
    }
    if (movedBase && connection === "done")
      return (
        <>
          <p>{t.moved}</p>
          {again}
        </>
      );
    if (connection !== "done") return note(t.requestLater);
    return (
      <>
        <p>{designChoice === "skip" ? t.quickPromise : t.promise}</p>
        <p className="text-sm text-muted-foreground">{t.templateLimit}</p>
        <fieldset className="min-w-0 space-y-2" disabled={busy}>
          <legend className="mb-2 font-medium">{t.designChoice}</legend>
          <RadioCard
            name="scaffold-design"
            value="auto"
            checked={designChoice === "auto"}
            onChange={() => setDesignChoice("auto")}
          >
            <strong className="block">{t.designFirst}</strong>
            <span className="block text-sm text-muted-foreground">{t.designHint}</span>
          </RadioCard>
          <RadioCard
            name="scaffold-design"
            value="skip"
            checked={designChoice === "skip"}
            onChange={() => setDesignChoice("skip")}
          >
            <strong className="block">{t.quick}</strong>
            <span className="block text-sm text-muted-foreground">{t.quickHint}</span>
          </RadioCard>
        </fieldset>
        {action(t.open, () => void run({ kind: "scaffold", input: { designChoice } }))}
      </>
    );
  }

  const value = name ?? intent.target.name;
  const details: [string, ReactNode][] = [
    [
      t.repository,
      <>
        <p>{repositoryMessages[locale].operation1}</p>
        {operationDetail("create_repository")}
        {intent.repositoryUrl && (
          <a className="inline-flex items-center gap-1 underline break-all" href={intent.repositoryUrl}>
            {intent.repositoryUrl}
            <ExternalLink className="h-4 w-4 shrink-0" aria-hidden="true" />
          </a>
        )}
      </>,
    ],
    [
      t.commit,
      <>
        <p>{repositoryMessages[locale].operation2}</p>
        {operationDetail("create_seed")}
        {intent.seedCommit && (
          <p className="font-mono">
            {intent.seedCommit.slice(0, 12)} <CopyButton value={intent.seedCommit} />
          </p>
        )}
      </>,
    ],
    [
      t.project,
      project === "attention" ? (
        <>
          <p>{t.projectHint}</p>
          <label className="block">
            {t.projectName}
            <Input
              className="block w-full"
              maxLength={200}
              value={value}
              onChange={(e) => setName(e.target.value)}
            />
          </label>
          {action(t.createProject, () => void run({ kind: "project", name: value }))}
        </>
      ) : (
        note(project === "done" ? t.projectDone : operationMessages[locale].notStarted)
      ),
    ],
    [t.connection, connectionDetail()],
    [t.request, requestDetail()],
  ];
  const messages: Record<string, string> = refusalMessages[locale];
  // Lỗi của một lệnh nằm ở bước đang làm; hết bước thì ở bước cuối.
  const failedAt = current < 0 ? states.length - 1 : current;

  return (
    <ol ref={list} className="space-y-3" aria-label={t.list}>
      {details.map(([title, detail], index) => {
        const state = states[index];
        const Icon = icons[state];
        return (
          <li
            key={title}
            data-state={state}
            tabIndex={-1}
            aria-current={index === current ? "step" : undefined}
            className="flex items-start gap-2 rounded-md border border-border p-3"
          >
            <Icon className="mt-0.5 h-5 w-5 shrink-0" aria-hidden="true" />
            <div className="min-w-0 flex-1 space-y-2">
              <p className="flex flex-wrap justify-between gap-2">
                <strong>{title}</strong>
                <span className="text-sm text-muted-foreground">{t[state]}</span>
              </p>
              {detail}
              {index === failedAt && refused && <p role="alert">{messages[refused] ?? messages.general}</p>}
            </div>
          </li>
        );
      })}
    </ol>
  );
}
