"use client";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { stageLabel, workflowLabel } from "@/lib/registry";
import { useStudio } from "@/lib/studio-provider";
import type { EvaluationCaseDetail } from "@/lib/studio-client";
import { Card, Pending, State, useLoad, useMessages } from "./parts";
import { Reasons, Result, Score } from "./result";

export function CaseDetail({ id, version, back }: { id: string; version: string; back: () => void }) {
  const { client } = useStudio();
  const { m } = useMessages();
  const { data, error, reload } = useLoad(client ? `case:${id}/${version}` : null, () =>
    client!.evaluationCase(id, version),
  );
  return (
    <div className="space-y-4">
      <Button variant="link" onClick={back}>
        {m.back}
      </Button>
      {data ? <Detail first={data} /> : <Pending error={error} reload={reload} />}
    </div>
  );
}

function Detail({ first }: { first: EvaluationCaseDetail }) {
  const { client } = useStudio();
  const { m, locale, time, number } = useMessages();
  const [extra, setExtra] = useState<EvaluationCaseDetail[]>([]);
  const [failed, setFailed] = useState(false);
  const found = first.case;
  const sealed = found.split === "holdout";
  const pages = [first, ...extra];
  const history = pages.flatMap((page) => page.history);
  const cursor = pages.at(-1)!.nextCursor;
  async function more() {
    setFailed(false);
    try {
      const next = await client!.evaluationCase(found.id, found.version, cursor!);
      setExtra((old) => [...old, next]);
    } catch {
      setFailed(true);
    }
  }
  return (
    <>
      <Card title={`${found.id} · ${m.version} ${found.version}`}>
        {sealed ? (
          <p>{m.holdoutWhy}</p>
        ) : (
          <>
            <p>{found.workflow ? workflowLabel(found.workflow) : m.noWorkflow}</p>
            {found.stage && <p>{stageLabel(found.stage, locale)}</p>}
            {found.description && <p>{found.description}</p>}
          </>
        )}
        <dl className="grid gap-3 sm:grid-cols-3">
          {(["contract", "simulated", "live"] as const).map((kind) => (
            <div key={kind}>
              <dt className="mb-1 text-muted-foreground">{m[kind]}</dt>
              <dd>
                <Result value={found.results[kind]} sealed={sealed} />
              </dd>
            </div>
          ))}
        </dl>
      </Card>
      <Card title={m.history}>
        {history.length === 0 ? (
          <p>{m.noHistory}</p>
        ) : (
          <ol className="divide-y divide-border">
            {history.map((item, index) => (
              <li key={index} className="space-y-2 py-3">
                <p className="flex flex-wrap items-center gap-3">
                  <span className="font-medium">{m[item.evidenceKind]}</span>
                  <State value={item.result.verdict} />
                </p>
                {!sealed && (
                  <>
                    <p className="flex flex-wrap gap-x-4 gap-y-1 text-muted-foreground">
                      <span>
                        {m.recorded}: {time(item.result.recordedAt)}
                      </span>
                      <span className="[overflow-wrap:anywhere]">
                        {m.subject}: <code>{item.result.subjectVersion.slice(0, 12)}</code>
                      </span>
                      <Score lower={item.result.lower.value} upper={item.result.upper.value} />
                      <span>
                        {m.tokens}:{" "}
                        {item.result.tokens.value === null ? m.notMeasured : number(item.result.tokens.value)}
                      </span>
                    </p>
                    {item.result.blockingFacts.length > 0 && (
                      <p className="flex flex-col">
                        <Reasons codes={item.result.blockingFacts} />
                      </p>
                    )}
                    {item.stages.length > 0 && (
                      <ul aria-label={m.stages} className="space-y-1 pl-4">
                        {item.stages.map((stage) => (
                          <li key={stage.stage} className="flex flex-wrap items-center gap-2">
                            <span>{stageLabel(stage.stage, locale)}</span>
                            <State value={stage.verdict} />
                            <Score lower={stage.lower} upper={stage.upper} />
                            <Reasons codes={stage.blockingFacts} />
                          </li>
                        ))}
                      </ul>
                    )}
                  </>
                )}
              </li>
            ))}
          </ol>
        )}
        {failed && <p role="alert">{m.loadError}</p>}
        {cursor && (
          <Button variant="outline" onClick={() => void more()}>
            {m.more}
          </Button>
        )}
      </Card>
    </>
  );
}
