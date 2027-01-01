"use client";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { useCallback, useRef, useState, type RefObject } from "react";
import { useRouter } from "next/navigation";
import { useWritable } from "@/components/async-state";
import { SimulatedAction } from "@/components/simulated-badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { useLocale, useT } from "@/lib/i18n/provider";
import {
  isRequestable,
  registry,
  resolveStages,
  stageDefinition,
  stageLabel,
  workflowLabel,
  type Workflow,
} from "@/lib/registry";
import { useCommandIntent, useStudio } from "@/lib/studio-provider";
import type { CommandResult, NewRequest, WriteKey } from "@/lib/studio-client";

import { DesignChoice } from "@/features/system-design/design-choice";
import { CommandResultMessage } from "./command-result";

export function RequestForm({
  open,
  setOpen,
  openButton,
}: {
  open: boolean;
  setOpen: (open: boolean) => void;
  openButton: RefObject<HTMLButtonElement | null>;
}) {
  const t = useT();
  const { locale } = useLocale();
  const router = useRouter();
  const { client, projectId, snapshot } = useStudio();
  const [designChoice, setDesignChoice] = useState<"auto" | "always" | "skip">("auto");
  const writable = useWritable();
  const [title, setTitle] = useState("");
  const [description, setDescription] = useState("");
  const [workflow, setWorkflow] = useState<Workflow | null>(null);
  const [ui, setUi] = useState(false);
  const [backend, setBackend] = useState(false);
  const [baseline, setBaseline] = useState(false);
  const [errors, setErrors] = useState(false);
  const [pending, setPending] = useState(false);
  const busy = useRef(false);
  const intentBody = useRef<Omit<NewRequest & WriteKey, "idempotencyKey"> | null>(null);
  const titleRef = useRef<HTMLInputElement>(null);
  const workflowRef = useRef<HTMLInputElement>(null);
  const [result, setResult] = useState<CommandResult<{ key: string }> | "unknown" | null>(null);
  const send = useCallback(
    (input: NewRequest & WriteKey) => (client ? client.createRequest(input) : Promise.reject()),
    [client],
  );
  const create = useCommandIntent<NewRequest & WriteKey, { key: string }>(send);
  async function finish(next: CommandResult<{ key: string }>) {
    setResult(next);
    if (next.kind !== "pending") intentBody.current = null;
    if (next.kind === "recorded") {
      setDesignChoice("auto");
      setTitle("");
      setDescription("");
      setWorkflow(null);
      setUi(false);
      setBackend(false);
      setBaseline(false);
      setErrors(false);
      setResult(null);
      setOpen(false);
      router.push(`/requests/${encodeURIComponent(next.value.key)}`);
    }
  }
  async function submit(draft: boolean) {
    if (busy.current || !writable) return;
    setErrors(true);
    if (result !== "unknown" && !title.trim()) {
      titleRef.current?.focus();
      return;
    }
    if (result !== "unknown" && !workflow) {
      workflowRef.current?.focus();
      return;
    }
    busy.current = true;
    setPending(true);
    try {
      const body =
        result === "unknown"
          ? intentBody.current
          : workflow
            ? {
                projectId,
                title: title.trim(),
                description: description.trim() || undefined,
                workflow,
                touchesUi: ui || workflow === "ui-feature",
                touchesBackend: backend,
                hasApprovedBaseline: (ui || workflow === "ui-feature") && baseline,
                draft,
                ...(["feature", "ui-feature", "refactor"].includes(workflow)
                  ? {
                      designChoice:
                        snapshot?.repositoryHasCode === false && designChoice === "skip"
                          ? ("auto" as const)
                          : designChoice,
                    }
                  : {}),
              }
            : null;
      if (!body) return;
      intentBody.current = body;
      await finish(await create(body));
    } catch {
      setResult("unknown");
    } finally {
      busy.current = false;
      setPending(false);
    }
  }
  async function follow() {
    if (!client || !result || result === "unknown" || result.kind !== "pending" || busy.current) return;
    busy.current = true;
    setPending(true);
    try {
      const next = await client.getCommandStatus(result.statusUrl);
      if (next.kind === "recorded" && "key" in next.value)
        await finish({ kind: "recorded", value: next.value });
      else if (next.kind !== "recorded") setResult(next);
    } catch {
      setResult("unknown");
    } finally {
      busy.current = false;
      setPending(false);
    }
  }
  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogContent
        className="max-h-[90vh] max-w-2xl overflow-y-auto"
        onCloseAutoFocus={(event) => {
          event.preventDefault();
          openButton.current?.focus();
        }}
      >
        <DialogTitle className="text-xl font-semibold">{t("requests.new")}</DialogTitle>
        <DialogDescription className="mt-1 text-sm text-muted-foreground">
          {t("requests.dialogDescription")}
        </DialogDescription>
        <div className="mt-4 space-y-4 text-sm">
          <div>
            <label htmlFor="request-title">{t("requests.titleField")}</label>
            <Input
              ref={titleRef}
              id="request-title"
              maxLength={200}
              className="mt-1 w-full bg-sunken"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              aria-invalid={errors && !title.trim()}
              aria-describedby={errors && !title.trim() ? "title-error" : undefined}
            />
            {errors && !title.trim() && (
              <p id="title-error" className="text-danger">
                {t("requests.titleError")}
              </p>
            )}
          </div>
          <div>
            <label htmlFor="request-description">{t("requests.descriptionField")}</label>
            <Textarea
              id="request-description"
              maxLength={10000}
              className="mt-1 w-full bg-sunken"
              value={description}
              onChange={(e) => setDescription(e.target.value)}
            />
          </div>
          <fieldset aria-describedby={errors && !workflow ? "workflow-error" : undefined}>
            <legend className="font-semibold">{t("requests.workflow")}</legend>
            <div className="grid gap-2 sm:grid-cols-2">
              {Object.keys(registry.workflows)
                .filter(isRequestable)
                .map((name, index) => (
                  <label
                    className={`flex gap-2 rounded-[10px] border p-3 ${workflow === name ? "border-brand bg-selected" : "border-border bg-card"}`}
                    key={name}
                  >
                    <input
                      ref={index === 0 ? workflowRef : undefined}
                      type="radio"
                      className="mt-0.5 size-4 shrink-0 self-start accent-brand"
                      name="workflow"
                      value={name}
                      checked={workflow === name}
                      onChange={() => {
                        setWorkflow(name);
                        if (name === "ui-feature") setUi(true);
                      }}
                    />
                    <span>
                      <strong>{workflowLabel(name)}</strong>
                      <br />
                      <span className="text-sm text-muted-foreground">
                        {t("requests.gates")}:{" "}
                        {resolveStages(
                          name,
                          {
                            touches_ui: ui || name === "ui-feature",
                            touches_backend: backend,
                            has_approved_baseline: baseline && (ui || name === "ui-feature"),
                          },
                          [],
                        )
                          .filter((step) => !step.skipped && stageDefinition(step.stageId).kind === "gate")
                          .map((step) => stageLabel(step.stageId, locale))
                          .join(", ")}
                      </span>
                      <br />
                      <span className="text-sm text-muted-foreground">{t(`requests.workflow.${name}`)}</span>
                    </span>
                  </label>
                ))}
            </div>
            {errors && !workflow && (
              <p id="workflow-error" className="text-danger">
                {t("requests.workflowError")}
              </p>
            )}
          </fieldset>
          {workflow && ["feature", "ui-feature", "refactor"].includes(workflow) && (
            <DesignChoice
              locale={locale}
              value={designChoice}
              hasCode={snapshot?.repositoryHasCode !== false}
              onChange={setDesignChoice}
              requestKind={workflow as "feature" | "ui-feature" | "refactor"}
            />
          )}
          <label className="block">
            <Checkbox
              className="align-text-bottom"
              checked={ui}
              disabled={workflow === "ui-feature"}
              onChange={(e) => setUi(e.target.checked)}
            />{" "}
            {t("requests.ui")}
          </label>
          {workflow === "ui-feature" && <p className="text-sm">{t("requests.uiRequired")}</p>}
          <label className="block">
            <Checkbox
              className="align-text-bottom"
              checked={backend}
              onChange={(e) => setBackend(e.target.checked)}
            />{" "}
            {t("requests.backend")}
          </label>
          {ui && (
            <label className="block">
              <Checkbox
                className="align-text-bottom"
                checked={baseline}
                onChange={(e) => setBaseline(e.target.checked)}
              />{" "}
              {t("requests.baseline")}
            </label>
          )}
          <div className="flex flex-wrap items-center gap-2">
            <SimulatedAction />
            <Button
              disabled={
                !writable || pending || (result !== null && result !== "unknown" && result.kind === "pending")
              }
              onClick={() => void submit(false)}
            >
              {t("requests.create")}
            </Button>
            <Button
              variant="outline"
              disabled={
                !writable || pending || (result !== null && result !== "unknown" && result.kind === "pending")
              }
              onClick={() => void submit(true)}
            >
              {t("requests.draft")}
            </Button>
            <Button variant="ghost" onClick={() => setOpen(false)}>
              {t("requests.close")}
            </Button>
          </div>
          <CommandResultMessage result={result} pending={pending} follow={() => void follow()} />
        </div>
      </DialogContent>
    </Dialog>
  );
}
