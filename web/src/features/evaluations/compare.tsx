"use client";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Select, SelectField } from "@/components/ui/select";
import { Table, TableCell, TableHead, TableRow } from "@/components/ui/table";
import { useStudio } from "@/lib/studio-provider";
import type { SubjectView } from "@/lib/studio-client";
import { Card, Pending, useLoad, useMessages } from "./parts";
import { Reasons, Result } from "./result";

export function Compare({ versions }: { versions: SubjectView[] }) {
  const { m } = useMessages();
  const [left, setLeft] = useState(versions[1]?.version ?? "");
  const [right, setRight] = useState(versions[0]?.version ?? "");
  const [asked, setAsked] = useState<{ left: string; right: string } | null>(null);
  return (
    <Card title={m.compare}>
      {versions.length < 2 ? (
        <p>{m.needTwo}</p>
      ) : (
        <div className="flex flex-wrap items-end gap-3">
          {(
            [
              [m.left, left, setLeft],
              [m.right, right, setRight],
            ] as const
          ).map(([label, value, set]) => (
            <SelectField key={label} label={label} layout="stacked">
              <Select value={value} onChange={(event) => set(event.target.value)}>
                {versions.map((item) => (
                  <option key={item.version} value={item.version}>
                    {item.version.slice(0, 12)}
                  </option>
                ))}
              </Select>
            </SelectField>
          ))}
          <Button variant="outline" disabled={left === right} onClick={() => setAsked({ left, right })}>
            {m.runCompare}
          </Button>
        </div>
      )}
      {asked && <Compared {...asked} />}
    </Card>
  );
}

function Compared({ left, right }: { left: string; right: string }) {
  const { client } = useStudio();
  const { m, number } = useMessages();
  const { data, error, reload } = useLoad(client ? `compare:${left}:${right}` : null, () =>
    client!.evaluationComparison(left, right),
  );
  if (!data) return <Pending error={error} reload={reload} />;
  return (["contract", "simulated", "live"] as const).map((kind) => (
    <section key={kind} aria-label={m[kind]} className="space-y-2">
      <h3 className="font-semibold">{m[kind]}</h3>
      {data[kind].length === 0 ? (
        <p>{m.noCompared}</p>
      ) : (
        <ul className="divide-y divide-border">
          {data[kind].map((item) => {
            const sealed = item.split === "holdout";
            return (
              <li key={`${item.id}/${item.version}`} className="space-y-2 py-2">
                <p className="font-medium [overflow-wrap:anywhere]">
                  {item.id} · {m.version} {item.version}
                </p>
                <Table stacked className="table-fixed text-left">
                  <thead role="rowgroup">
                    <TableRow>
                      <TableHead className="p-2">{m.left}</TableHead>
                      <TableHead className="p-2">{m.right}</TableHead>
                    </TableRow>
                  </thead>
                  <tbody role="rowgroup">
                    <TableRow className="align-top">
                      <TableCell label={m.left} className="p-2">
                        <Result value={item.left} sealed={sealed} />
                      </TableCell>
                      <TableCell label={m.right} className="p-2">
                        <Result value={item.right} sealed={sealed} />
                      </TableCell>
                    </TableRow>
                  </tbody>
                </Table>
                {sealed ? (
                  <p className="text-muted-foreground">{m.holdoutWhy}</p>
                ) : (
                  <>
                    <p>
                      {m.tokenDifference}:{" "}
                      {item.tokenDifference.value === null
                        ? m.notMeasured
                        : number(item.tokenDifference.value)}
                    </p>
                    <p className="flex flex-col text-muted-foreground">
                      <span>{item.better ? m.better : m.notBetter}</span>
                      {item.exclusionReasons.length ? (
                        <Reasons codes={item.exclusionReasons} />
                      ) : (
                        <span>{m.noExclusions}</span>
                      )}
                    </p>
                  </>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </section>
  ));
}
