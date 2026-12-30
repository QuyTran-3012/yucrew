"use client";
import { Select, SelectField } from "@/components/ui/select";
import { Table, TableCell, TableHead, TableRow } from "@/components/ui/table";
import { workflowLabel } from "@/lib/registry";
import { useStudio } from "@/lib/studio-provider";
import type { EvaluationCase } from "@/lib/studio-client";
import { CaseDetail } from "./case-detail";
import type { Go } from "./evaluations";
import { Pending, useLoad, useMessages } from "./parts";
import { Result } from "./result";

const kinds = ["contract", "simulated", "live"] as const;
const verdicts = ["passed", "failed", "blocked", "incomplete", "not_measured"] as const;

function matches(item: EvaluationCase, workflow: string, kind: string, result: string) {
  if (workflow && (item.split === "holdout" || item.workflow !== workflow)) return false;
  const chosen = kinds.filter((name) => !kind || name === kind).map((name) => item.results[name]);
  if (result === "not_measured") return chosen.some((value) => !value);
  if (result) return chosen.some((value) => value?.verdict === result);
  return !kind || chosen.some(Boolean);
}

export function CasesTab({ params, go }: { params: URLSearchParams; go: Go }) {
  const id = params.get("case");
  const version = params.get("version");
  if (id && version) return <CaseDetail id={id} version={version} back={() => go({ tab: "cases" })} />;
  return <CaseList params={params} go={go} />;
}

function CaseList({ params, go }: { params: URLSearchParams; go: Go }) {
  const { client } = useStudio();
  const { m } = useMessages();
  const { data, error, reload } = useLoad(client ? "cases" : null, () => client!.evaluationCases());
  if (!data) return <Pending error={error} reload={reload} />;
  if (data.length === 0) return <p>{m.noCases}</p>;
  const filter = {
    workflow: params.get("workflow") ?? "",
    kind: params.get("kind") ?? "",
    result: params.get("result") ?? "",
  };
  const workflows = [...new Set(data.flatMap((item) => (item.split === "train" && item.workflow) || []))];
  const rows = data.filter((item) => matches(item, filter.workflow, filter.kind, filter.result));
  const options = {
    workflow: workflows.map((name) => [name, workflowLabel(name)]),
    kind: kinds.map((name) => [name, m[name]]),
    result: verdicts.map((name) => [name, name === "not_measured" ? m.notMeasured : m[name]]),
  };
  const columns = [m.case, m.workflow, ...kinds.map((name) => m[name])];
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap gap-3">
        {(["workflow", "kind", "result"] as const).map((name) => (
          <SelectField key={name} label={m[name]} layout="inline">
            <Select
              value={filter[name]}
              onChange={(event) => go({ tab: "cases", ...filter, [name]: event.target.value }, true)}
            >
              <option value="">{m.all}</option>
              {options[name].map(([value, label]) => (
                <option key={value} value={value}>
                  {label}
                </option>
              ))}
            </Select>
          </SelectField>
        ))}
      </div>
      {data.some((item) => item.split === "holdout") && (
        <p className="text-muted-foreground">{m.holdoutWhy}</p>
      )}
      {rows.length === 0 ? (
        <p>{m.noMatch}</p>
      ) : (
        <Table stacked aria-label={m.cases} className="text-left">
          <thead role="rowgroup">
            <TableRow>
              {columns.map((title) => (
                <TableHead key={title} className="p-2">
                  {title}
                </TableHead>
              ))}
            </TableRow>
          </thead>
          <tbody role="rowgroup">
            {rows.map((item) => {
              const sealed = item.split === "holdout";
              return (
                <TableRow key={`${item.id}/${item.version}`} className="align-top">
                  <TableCell className="p-2">
                    <a
                      className="text-link underline"
                      href={`?${new URLSearchParams({ tab: "cases", case: item.id, version: item.version })}`}
                      onClick={(event) => {
                        event.preventDefault();
                        go({ tab: "cases", case: item.id, version: item.version });
                      }}
                    >
                      {item.id}
                    </a>
                    <div className="text-muted-foreground">
                      {m.version} {item.version}
                    </div>
                  </TableCell>
                  <TableCell label={m.workflow} className="p-2">
                    {sealed ? m.holdout : item.workflow ? workflowLabel(item.workflow) : m.noWorkflow}
                  </TableCell>
                  {kinds.map((kind) => (
                    <TableCell key={kind} label={m[kind]} className="min-w-28 p-2">
                      <Result value={item.results[kind]} sealed={sealed} />
                    </TableCell>
                  ))}
                </TableRow>
              );
            })}
          </tbody>
        </Table>
      )}
    </div>
  );
}
