"use client";
import type { EvaluationResultView } from "@/lib/studio-client";
import { State, useMessages } from "./parts";

export function Score({ lower, upper }: { lower: number | null; upper: number | null }) {
  const { m, number } = useMessages();
  const known = lower !== null && upper !== null;
  const range = known
    ? lower === upper
      ? number(lower)
      : `${number(lower)}–${number(upper)}`
    : m.notMeasured;
  return (
    <span className="whitespace-nowrap">
      {m.score}: {range}
    </span>
  );
}

export function Reasons({ codes }: { codes: string[] }) {
  const { why } = useMessages();
  return codes.map((code) => <span key={code}>{why(code)}</span>);
}

/** `sealed` (holdout): chỉ kết luận, không điểm và không lý do, kể cả khi câu trả lời có. */
export function Result({ value, sealed }: { value: EvaluationResultView | null; sealed: boolean }) {
  const { m } = useMessages();
  if (!value) return <span className="text-muted-foreground">{m.notMeasured}</span>;
  if (sealed) return <State value={value.verdict} />;
  return (
    <div className="flex flex-col items-start gap-1">
      <State value={value.verdict} />
      <Score lower={value.lower.value} upper={value.upper.value} />
      {value.blockingFacts.length ? (
        <Reasons codes={value.blockingFacts} />
      ) : value.verdict === "blocked" ? (
        <span>{m.noReason}</span>
      ) : null}
    </div>
  );
}
