"use client";
import { CircleCheck, OctagonAlert } from "lucide-react";
import { Sha } from "@/components/sha";
import { useStudio } from "@/lib/studio-provider";
import type { ReleaseView } from "@/lib/studio-client";
import { Card, Pending, State, useLoad, useMessages } from "./parts";

const platforms = { linux: "Linux", wsl: "WSL", windows: "Windows" };

export function ReleaseTab() {
  const { client } = useStudio();
  const { data, error, reload } = useLoad(client ? "release" : null, () => client!.releaseView());
  if (!data) return <Pending error={error} reload={reload} />;
  return (
    <div className="space-y-4">
      <Conclusion data={data} />
      <Items title="dependencies" items={data.dependencies} />
      <Evidence codes={data.evidence} />
      <Items title="capabilities" items={data.capabilities} />
    </div>
  );
}

function Conclusion({ data }: { data: ReleaseView }) {
  const { m, why, fill } = useMessages();
  const Icon = data.allowed ? CircleCheck : OctagonAlert;
  const count = (prefix: string) => data.missing.filter((code) => code.startsWith(prefix)).length;
  const reasons = [
    ...data.missing.filter((code) => code.startsWith("current:")).map(why),
    ...(
      [
        ["dependency:", m.unmetDependencies],
        ["evidence:", m.unmetEvidence],
        ["capability:", m.unmetCapabilities],
      ] as const
    )
      .filter(([prefix]) => count(prefix))
      .map(([prefix, text]) => fill(text, { count: count(prefix) })),
    ...data.missing.filter((code) => !/^(current|dependency|evidence|capability):/.test(code)).map(why),
  ];
  const clis = Object.entries(data.clis);
  return (
    <section
      aria-label={data.allowed ? m.allowed : m.notAllowed}
      className={`space-y-3 rounded-xl border border-border p-4 ${data.allowed ? "bg-success-surface" : "bg-danger-surface"}`}
    >
      <h2
        className={`flex items-center gap-2 text-xl font-semibold ${data.allowed ? "text-success" : "text-danger"}`}
      >
        <Icon aria-hidden="true" size={22} />
        {data.allowed ? m.allowed : m.notAllowed}
      </h2>
      {reasons.length > 0 && (
        <ul className="list-disc pl-5">
          {reasons.map((text) => (
            <li key={text}>{text}</li>
          ))}
        </ul>
      )}
      <dl className="grid gap-x-4 gap-y-2 sm:grid-cols-[max-content_1fr]">
        <dt className="text-muted-foreground">{m.platform}</dt>
        <dd>{platforms[data.profile]}</dd>
        <dt className="text-muted-foreground">{m.commit}</dt>
        <dd>{data.commit ? <Sha value={data.commit} /> : m.notMeasured}</dd>
        <dt className="text-muted-foreground">{m.image}</dt>
        <dd className="break-all">{data.imageDigest ?? m.notMeasured}</dd>
        <dt className="text-muted-foreground">{m.clis}</dt>
        <dd>{clis.length ? clis.map(([cli, version]) => `${cli} ${version}`).join(", ") : m.notMeasured}</dd>
      </dl>
    </section>
  );
}

function Items({
  title,
  items,
}: {
  title: "dependencies" | "capabilities";
  items: ReleaseView["dependencies"];
}) {
  const { m, why } = useMessages();
  return (
    <Card title={m[title]}>
      {items.length === 0 ? (
        <p>{m.noItems}</p>
      ) : (
        <ul className="divide-y divide-border">
          {items.map((item) => (
            <li key={item.name} className="flex flex-wrap items-center gap-3 py-2">
              <span className="min-w-32 font-medium [overflow-wrap:anywhere]">{item.name}</span>
              <State value={item.state} />
              {item.reason && <span className="text-muted-foreground">{why(item.reason)}</span>}
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

function Evidence({ codes }: { codes: ReleaseView["evidence"] }) {
  const { m, why, fill } = useMessages();
  // Lý do để ngỏ của bảng phát hành là câu viết sẵn, không phải mã.
  const reason = (value: string) => (/^[a-z_:]+$/.test(value) ? why(value) : value);
  return (
    <Card title={m.evidence}>
      {codes.length === 0 ? (
        <p>{m.noItems}</p>
      ) : (
        <ul className="divide-y divide-border">
          {codes.map((item) => (
            <li key={item.code} className="py-2">
              <details>
                <summary className="cursor-pointer rounded-md py-1 focus-visible:outline-3 focus-visible:outline-offset-3 focus-visible:outline-ring">
                  <span className="mr-3 font-medium">{item.code}</span>
                  <State value={item.state} />
                  <span className="ml-3">{item.situation}</span>
                </summary>
                <div className="space-y-2 pl-4 pt-2">
                  <p className="text-muted-foreground">{fill(m.tests, { count: item.tests.length })}</p>
                  {item.tests.length === 0 && <p>{m.noTests}</p>}
                  <ul className="space-y-2">
                    {item.tests.map((test) => (
                      <li key={`${test.suite}:${test.id}`} className="flex flex-wrap items-center gap-2">
                        <State value={test.state} />
                        <code className="min-w-0 [overflow-wrap:anywhere]">
                          {test.suite} · {test.id}
                        </code>
                        {test.reason && <span className="text-muted-foreground">{reason(test.reason)}</span>}
                      </li>
                    ))}
                  </ul>
                </div>
              </details>
              {item.reason && item.state !== "met" && (
                <p className="text-muted-foreground">{reason(item.reason)}</p>
              )}
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}
