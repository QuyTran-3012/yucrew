"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { useStudio } from "@/lib/studio-provider";
import { useWritable, WritableScope } from "@/components/async-state";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { stageLabel } from "@/lib/registry";
import type { AgentDraft, AgentRegistry, DraftChanges, DraftResult } from "@/lib/agent-management";
import { RegistryLibrary } from "./registry-library";
import { sameLibrary, validLibrary, type LibraryPolicyView } from "./library-values";
import { libraryMessages } from "./library-messages";
import { RegistryForm } from "./registry-form";
import { RegistryDraft } from "./registry-draft";
import { changesOf, invalidFields, valuesOf } from "./form-values";
import { RegistryApproval } from "./registry-approval";
import { activationProblem } from "./activation-messages";
import { useCommand } from "./use-command";
import { editorMessages } from "./editor-messages";

type Stage = AgentRegistry["stages"][number];
type Props = {
  stage: Stage;
  stages: Stage[];
  locale: "en" | "vi";
  onSelectStage: (id: string) => void;
  onDirtyChange?: (dirty: boolean) => void;
  onApproved?: () => Promise<Stage | void>;
  pointerRevision?: number;
  children?: React.ReactNode;
};
export function RegistryEditor({
  stage,
  stages,
  locale,
  onSelectStage,
  onDirtyChange,
  onApproved,
  pointerRevision,
  children,
}: Props) {
  const { client } = useStudio();
  const writable = useWritable();
  const m = editorMessages[locale];
  const [library, setLibrary] = useState<LibraryPolicyView | null>(null);
  const [draft, setDraft] = useState<AgentDraft | null>(null);
  const [values, setValues] = useState(() => valuesOf(stage));
  const [saved, setSaved] = useState(() => valuesOf(stage));
  const [loading, setLoading] = useState(true);
  const [loadFailed, setLoadFailed] = useState(false);
  const { busy, lost, run: runCommand, resend } = useCommand();
  const [evaluatedDigest, setEvaluatedDigest] = useState<string | null>(null);
  const needsEvaluationConfirm = !draft?.checkedDigest || evaluatedDigest !== draft.checkedDigest;
  const [noticeLocation, setNoticeLocation] = useState<"actions" | "approval">("actions");
  const [noticeCode, setNoticeCode] = useState<string | null>(null);
  const [notice, setNotice] = useState<{ text: string; problem: boolean } | null>(null);
  const [message, setMessage] = useState<{
    key: keyof typeof editorMessages.en;
    problem: boolean;
    code?: string;
  } | null>(null);
  const [conflict, setConflict] = useState(false);
  const [other, setOther] = useState<Stage | null>(null);
  const [confirm, setConfirm] = useState(false);
  const stageRef = useRef({ stage, stages });
  useEffect(() => {
    stageRef.current = { stage, stages };
  }, [stage, stages]);
  const stageId = stage.id;
  const messageRef = useRef<HTMLDivElement>(null);
  const displayMessage = lost ? { key: "lost" as const, problem: true } : message;
  const dirty = JSON.stringify(values) !== JSON.stringify(saved);
  useEffect(() => {
    onDirtyChange?.(dirty);
  }, [dirty, onDirtyChange]);
  useEffect(() => {
    if (!dirty) return;
    const warn = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = "";
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);
  useEffect(() => {
    if (message || notice || lost) messageRef.current?.focus();
  }, [message, notice, lost]);
  const read = useCallback(
    async (keep: boolean, updated?: Stage) => {
      if (!client) return;
      const { stages } = stageRef.current;
      const stage = updated ?? stageRef.current.stage;
      let cursor: string | undefined;
      const all: AgentDraft[] = [];
      do {
        const page = await client.agentDrafts(cursor);
        all.push(...page.items);
        cursor = page.nextCursor ?? undefined;
      } while (cursor);
      const found =
        all.find((d) => d.stageId === stageId && (d.state === "open" || d.state === "checked")) ?? null;
      const fresh = found ? await client.agentDraft(found.id) : null;
      setDraft(fresh);
      let policy: LibraryPolicyView | null = null;
      if (stageId === "plan") {
        const answer = await client.libraryPolicy();
        if (answer.kind === "done") policy = answer.value;
      }
      setLibrary(policy);
      const next = valuesOf(stage, fresh?.changes as DraftChanges | undefined, policy?.policy);
      setSaved(next);
      if (!keep) setValues(next);
      setOther(
        stages.find(
          (s) =>
            s.id !== stage.id &&
            s.role === stage.role &&
            all.some((d) => d.stageId === s.id && (d.state === "open" || d.state === "checked")),
        ) ?? null,
      );
      setLoading(false);
    },
    [client, stageId],
  );
  useEffect(() => {
    void Promise.resolve()
      .then(() => read(false))
      .catch(() => {
        setLoading(false);
        setLoadFailed(true);
        setMessage({ key: "error", problem: true });
      });
  }, [read]);
  async function run(
    command: () => Promise<DraftResult>,
    keep = false,
    success: "saved" | "checked" | "discarded" | "rebased" = "saved",
  ) {
    setNoticeLocation("actions");
    setMessage(null);
    setConflict(false);
    setNotice(null);
    await runCommand(command, async (result) => {
      try {
        if (result.kind === "recorded") {
          await read(keep);
          setMessage({ key: success, problem: false });
        } else if (result.kind === "stale") {
          await read(true);
          setConflict(true);
          setMessage({ key: "stale", problem: true });
        } else if (
          result.kind === "not_found" ||
          ((result.kind === "conflict" || result.kind === "refused") && result.code === "draft_closed")
        ) {
          await read(true);
          setMessage({ key: "closed", problem: true });
        } else {
          const code = result.kind === "conflict" || result.kind === "refused" ? result.code : "error";
          if (code === "draft_exists") await read(true);
          setMessage({
            key:
              code === "draft_exists"
                ? "exists"
                : code === "prompt_secret"
                  ? "secret"
                  : code === "invalid_request"
                    ? "invalid"
                    : "error",
            code: ["draft_exists", "prompt_secret", "invalid_request"].includes(code) ? undefined : code,
            problem: true,
          });
        }
      } catch {
        setMessage({ key: "error", problem: true });
      }
    });
  }
  function approve(input: Parameters<React.ComponentProps<typeof RegistryApproval>["onApprove"]>[0]) {
    if (!client || !draft || pointerRevision === undefined) return;
    const version = (stage.versionNumber ?? 0) + 1;
    const command = () =>
      client.activateDraft({
        id: draft.id,
        revision: draft.revision,
        etag: draft.etag,
        key: cryptoKey,
        pointerRevision,
        ...input,
      });
    const cryptoKey = crypto.randomUUID();
    setNoticeLocation("approval");
    setNoticeCode(null);
    setMessage(null);
    setConflict(false);
    setNotice(null);
    void runCommand(command, async (result) => {
      try {
        if (result.kind === "recorded" || result.kind === "stale") {
          const updated = await onApproved?.();
          await read(result.kind === "stale", updated || undefined);

          setEvaluatedDigest(null);
          setMessage(null);
          const recorded = result.kind === "recorded";
          if (recorded) setNoticeLocation("actions");
          setNotice({
            problem: !recorded,
            text: recorded
              ? locale === "vi"
                ? `Phiên bản ${version} được dùng cho request mới.`
                : `Version ${version} is in use for new requests.`
              : locale === "vi"
                ? "Bản nháp hoặc phiên bản đang dùng đã đổi. Hãy xem lại rồi duyệt."
                : "The draft or the version in use changed. Review it and approve again.",
          });
        } else {
          const code = result.kind === "conflict" || result.kind === "refused" ? result.code : "error";
          if (code === "evaluation_missing") setEvaluatedDigest(null);
          // Đã có đánh giá: không đòi xác nhận "chưa đánh giá" nữa, nếu không nút bị kẹt.
          if (code === "evaluation_exists") setEvaluatedDigest(draft.checkedDigest);
          setMessage(null);
          setNoticeCode(code);
          setNotice({ text: activationProblem(code, locale), problem: true });
        }
      } catch {
        setMessage({ key: "error", problem: true });
      }
    });
  }

  function save() {
    if (!client) return;
    const changes = changesOf(stage, values, library?.policy);
    const key = crypto.randomUUID();
    const command = draft
      ? () => client.editDraft({ id: draft.id, revision: draft.revision, etag: draft.etag, key, changes })
      : () => client.createDraft({ stageId: stage.id, changes, key });
    void run(command);
  }
  function action(kind: "check" | "discard" | "rebase") {
    if (!client || !draft) return;
    const input = { id: draft.id, revision: draft.revision, etag: draft.etag, key: crypto.randomUUID() };
    const command =
      kind === "check"
        ? () => client.checkDraft(input)
        : kind === "discard"
          ? () => client.discardDraft(input)
          : () => client.rebaseDraft(input);
    void run(
      command,
      kind === "rebase",
      kind === "check" ? "checked" : kind === "discard" ? "discarded" : "rebased",
    );
  }
  const libraryEdited =
    !sameLibrary(values.library, valuesOf(stage, undefined, library?.policy).library) ||
    !!draft?.changes.library?.global;
  const stageEdited =
    Object.keys(changesOf(stage, { ...values, library: null })).length > 0 ||
    (!!draft && !draft.changes.library?.global);
  const feedback = (
    <>
      {notice && !lost && (
        <div
          ref={messageRef}
          tabIndex={-1}
          role={notice.problem ? "alert" : "status"}
          className="rounded border border-border p-3"
        >
          {noticeCode === "release_receipt_missing" ? (
            <a className="text-link underline" href="/evaluations">
              {notice.text}
            </a>
          ) : (
            notice.text
          )}
        </div>
      )}
      {displayMessage && (
        <div
          ref={messageRef}
          tabIndex={-1}
          role={displayMessage.problem ? "alert" : "status"}
          className="rounded border border-border p-3"
        >
          <p>
            {m[displayMessage.key]}
            {"code" in displayMessage && displayMessage.code && ` (${displayMessage.code})`}
          </p>
          {lost && (
            <Button onClick={() => void resend()} disabled={busy}>
              {m.resend}
            </Button>
          )}
          {conflict && (
            <>
              <Button
                onClick={save}
                disabled={busy || invalidFields(values).length > 0 || !validLibrary(values.library)}
              >
                {m.mine}
              </Button>
              <Button
                onClick={() => {
                  setValues(saved);
                  setConflict(false);
                  setMessage(null);
                }}
              >
                {m.theirs}
              </Button>
            </>
          )}
          {other && displayMessage.key === "exists" && (
            <Button variant="link" onClick={() => onSelectStage(other.id)}>
              {stageLabel(other.id, locale)}
            </Button>
          )}
        </div>
      )}
    </>
  );
  if (loadFailed) return <div role="alert">{m.error}</div>;
  if (loading)
    return (
      <>
        <p role="status">{m.loading}</p>
        {children}
      </>
    );
  return (
    <WritableScope writable={writable && !busy && !lost}>
      <div className="space-y-4">
        {draft && !draft.baseEffective && (
          <div className="rounded border border-warning p-3">
            <p>{m.base}</p>
            <Button disabled={busy || !!lost || !writable} onClick={() => action("rebase")}>
              {m.rebase}
            </Button>
          </div>
        )}
        <div className="grid min-w-0 gap-4 xl:grid-cols-2">
          <div className="min-w-0 space-y-4">
            <RegistryForm
              stage={stage}
              stages={stages}
              values={values}
              onChange={setValues}
              disabled={!writable || busy || !!lost || libraryEdited}
              locale={locale}
            />
            {libraryEdited && <p>{libraryMessages[locale].stageLocked}</p>}
            {stage.id === "plan" && library && (
              <RegistryLibrary
                policy={library}
                values={values.library ?? null}
                stages={library.defaultStages}
                onChange={(value) => setValues({ ...values, library: value })}
                disabled={!writable || busy || !!lost}
                stageEdited={stageEdited}
                checks={draft?.checkResult?.checks}
                locale={locale}
              />
            )}
            {noticeLocation === "actions" && feedback}
            <div className="flex flex-wrap gap-2">
              <Button
                disabled={
                  !writable ||
                  busy ||
                  !!lost ||
                  !dirty ||
                  invalidFields(values).length > 0 ||
                  !validLibrary(values.library)
                }
                onClick={save}
              >
                {m.save}
              </Button>
              {draft && (
                <>
                  <Button disabled={!writable || busy || !!lost || dirty} onClick={() => action("check")}>
                    {m.check}
                  </Button>
                  <Button
                    variant="outline"
                    disabled={!writable || busy || !!lost}
                    onClick={() => setConfirm(true)}
                  >
                    {m.discard}
                  </Button>
                </>
              )}
            </div>
            {children}
          </div>
          <div className="space-y-4">
            <RegistryDraft draft={draft} locale={locale} stageId={stage.id} unsaved={dirty} />
            {draft && (
              <RegistryApproval
                draft={draft}
                notice={noticeLocation === "approval" ? feedback : null}
                sources={draft.sources}
                nextVersion={(stage.versionNumber ?? 0) + 1}
                needsEvaluationConfirm={needsEvaluationConfirm}
                disabled={
                  busy || lost || !writable || dirty || !draft.baseEffective || pointerRevision === undefined
                }
                locale={locale}
                onApprove={approve}
              />
            )}
          </div>
        </div>
        <Dialog open={confirm} onOpenChange={setConfirm}>
          <DialogContent>
            <DialogTitle>{m.confirm}</DialogTitle>
            <DialogDescription>{m.confirmDescription}</DialogDescription>
            <div className="flex gap-2">
              <Button
                onClick={() => {
                  setConfirm(false);
                  action("discard");
                }}
              >
                {m.discard}
              </Button>
              <Button variant="outline" onClick={() => setConfirm(false)}>
                {m.cancel}
              </Button>
            </div>
          </DialogContent>
        </Dialog>
      </div>
    </WritableScope>
  );
}
