import { Checkbox } from "@/components/ui/checkbox";
import { Textarea } from "@/components/ui/textarea";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import type { AgentDraft } from "@/lib/agent-management";
import { activationMessages, validReason } from "./activation-messages";
type Source = { projectId: string; projectName: string; sourceDigests: string[] };
type Props = {
  draft: AgentDraft | null;
  nextVersion: number;
  sources: Source[];
  needsEvaluationConfirm: boolean;
  disabled: boolean;
  notice?: React.ReactNode;
  locale: "en" | "vi";
  onApprove: (input: {
    digest: string;
    reason: string;
    confirmUnevaluated: boolean;
    share: { digest: string; projects: { projectId: string; sourceDigests: string[] }[] } | null;
  }) => void;
};
export function RegistryApproval(props: Props) {
  return <ApprovalReason key={props.draft?.id} {...props} />;
}
function ApprovalReason(props: Props) {
  const [reason, setReason] = useState("");
  const key = JSON.stringify([props.draft?.checkedDigest, props.sources]);
  return <ApprovalFields key={key} {...props} reason={reason} setReason={setReason} />;
}
function ApprovalFields({
  draft,
  nextVersion,
  sources,
  needsEvaluationConfirm,
  disabled,
  locale,
  onApprove,
  notice,
  reason,
  setReason,
}: Props & { reason: string; setReason: (value: string) => void }) {
  const [confirmed, setConfirmed] = useState<string[]>([]);
  const [evaluation, setEvaluation] = useState(false);
  const m = activationMessages[locale];
  const digest = draft?.checkedDigest;
  const ready = digest && draft?.checkResult?.passed === true;
  const missing = [
    !validReason(reason) && m.reasonMissing,
    sources.some((s) => !confirmed.includes(s.projectId)) && m.shareMissing,
    needsEvaluationConfirm && !evaluation && m.evalMissing,
  ].filter(Boolean);
  return (
    <Card className="space-y-4 p-5">
      <h3 className="text-lg font-semibold">{m.approval}</h3>
      {!ready ? (
        <p>{m.check}</p>
      ) : (
        <>
          <p>{digest.slice(0, 12)}</p>
          <p>{m.applies}</p>
          <label className="block space-y-1">
            <span>{m.reason}</span>
            <Textarea
              className="w-full"
              value={reason}
              disabled={disabled}
              onChange={(e) => setReason(e.target.value)}
            />
          </label>
          {sources.map((source) => (
            <label className="flex items-center gap-2" key={source.projectId}>
              <Checkbox
                disabled={disabled}
                checked={confirmed.includes(source.projectId)}
                onChange={(e) =>
                  setConfirmed(
                    e.target.checked
                      ? [...confirmed, source.projectId]
                      : confirmed.filter((id) => id !== source.projectId),
                  )
                }
              />
              {m.share(source.projectName)}
            </label>
          ))}
          {needsEvaluationConfirm && (
            <div>
              <label className="flex items-center gap-2">
                <Checkbox
                  disabled={disabled}
                  checked={evaluation}
                  onChange={(e) => setEvaluation(e.target.checked)}
                />
                {m.evalConfirm}
              </label>
              <p>{m.evalExplanation}</p>
            </div>
          )}
          {missing.length > 0 && (
            <ul className="list-disc pl-5">
              {missing.map((entry) => (
                <li key={String(entry)}>{entry}</li>
              ))}
            </ul>
          )}
          {notice}
          <Button
            disabled={disabled || missing.length > 0}
            onClick={() =>
              onApprove({
                digest,
                reason,
                confirmUnevaluated: needsEvaluationConfirm && evaluation,
                share: sources.length
                  ? {
                      digest,
                      projects: sources.map(({ projectId, sourceDigests }) => ({ projectId, sourceDigests })),
                    }
                  : null,
              })
            }
          >
            {m.approve(nextVersion)}
          </Button>
        </>
      )}
    </Card>
  );
}
