"use client";
import { Table, TableCell, TableHead, TableRow } from "@/components/ui/table";
import { workflowLabel } from "@/lib/registry";
import { useStudio } from "@/lib/studio-provider";
import type { EvaluationMeasure, OfficeComparisonView } from "@/lib/studio-client";
import { Card, Pending, useLoad, useMessages } from "./parts";
import type { Messages } from "./messages";
import { Reasons } from "./result";

export function OfficeTab() {
  const { client } = useStudio();
  const { m, fill, time } = useMessages();
  const { data, error, reload } = useLoad(client ? "office" : null, () => client!.officeComparison());
  if (!data) return <Pending error={error} reload={reload} />;
  if (data.state === "not_measured") return <p className="[overflow-wrap:anywhere]">{m.notImported}</p>;
  return (
    <div className="space-y-4">
      <p className="text-muted-foreground">{fill(m.importedAt, { time: time(data.recordedAt) })}</p>
      {[data.overall, ...data.workflows].map((item) => (
        <Workflow key={item.workflow} item={item} />
      ))}
      <Card title={m.baseline}>
        <Facts
          rows={[
            ["sharedTokens", data.sharedTokens],
            ["conflictingRuns", data.conflictingRuns],
          ]}
        />
        {data.history.map(({ workflow, ...measures }) => (
          <section key={workflow} aria-label={workflowLabel(workflow)}>
            <h3 className="font-semibold">{workflowLabel(workflow)}</h3>
            <Facts rows={Object.entries(measures) as [keyof Messages, EvaluationMeasure][]} />
          </section>
        ))}
      </Card>
    </div>
  );
}

function useValue() {
  const { m, locale, number } = useMessages();
  return (name: string, value: number | null) => {
    if (value === null) return m.notMeasured;
    return /Rate|Share/.test(name)
      ? new Intl.NumberFormat(locale, { style: "percent", maximumFractionDigits: 1 }).format(value)
      : number(value);
  };
}

function Workflow({ item }: { item: OfficeComparisonView["overall"] }) {
  const { m } = useMessages();
  const show = useValue();
  const title = item.workflow === "overall" ? m.overall : workflowLabel(item.workflow);
  const names = Object.keys(item.aegisflow) as (keyof typeof item.aegisflow)[];
  return (
    <Card title={title}>
      <p className="font-medium">{m[`${item.verdict}_verdict`]}</p>
      <p className="flex flex-col text-muted-foreground">
        <Reasons codes={item.reasons} />
      </p>
      <Table stacked aria-label={title} className="text-left">
        <thead role="rowgroup">
          <TableRow>
            {[m.metric, m.aegisflow, m.aiOffice].map((text) => (
              <TableHead key={text} className="p-2">
                {text}
              </TableHead>
            ))}
          </TableRow>
        </thead>
        <tbody role="rowgroup">
          {names.map((name) => (
            <TableRow key={name}>
              <TableCell className="p-2">{m[name]}</TableCell>
              <TableCell label={m.aegisflow} className="p-2 tabular-nums">
                {show(name, item.aegisflow[name].value)}
              </TableCell>
              <TableCell label={m.aiOffice} className="p-2 tabular-nums">
                {show(name, item.aiOffice[name].value)}
              </TableCell>
            </TableRow>
          ))}
        </tbody>
      </Table>
    </Card>
  );
}

function Facts({ rows }: { rows: [keyof Messages, EvaluationMeasure][] }) {
  const { m } = useMessages();
  const show = useValue();
  return (
    <dl className="grid grid-cols-[1fr_max-content] gap-x-4 gap-y-1">
      {rows.map(([name, measure]) => (
        <div key={name} className="contents">
          <dt className="text-muted-foreground">{m[name]}</dt>
          <dd className="tabular-nums">{show(name, measure.value)}</dd>
        </div>
      ))}
    </dl>
  );
}
