import { DesignDiagram, type DiagramSource } from "./design-diagram";
import type { SystemDesign } from "@/generated/contracts";
import type { ReactNode } from "react";
import { messages, type SystemDesignLocale } from "./messages";

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section aria-label={title} className="min-w-0 space-y-3 rounded-xl border border-border bg-card p-4">
      <h2 className="text-base font-semibold">{title}</h2>
      {children}
    </section>
  );
}

function Empty({ text }: { text: string }) {
  return <p className="text-sm text-muted-foreground">{text}</p>;
}

export function DesignView({
  design,
  locale,
  diagram,
}: {
  design: SystemDesign;
  locale: SystemDesignLocale;
  diagram?: DiagramSource;
}) {
  const m = messages[locale];
  const componentNames = new Map(design.components.map((component) => [component.id, component.name]));
  const tableNames = new Map(design.data.map((table) => [table.id, table.name]));
  return (
    <div className="min-w-0 space-y-4 wrap-anywhere">
      <Section title={m.stack}>
        {design.stack.length ? (
          <div className="space-y-3">
            {design.stack.map((item) => (
              <article key={item.id} className="min-w-0 rounded-lg border border-border p-3">
                <h3 className="font-medium">
                  {item.name} {item.version}
                </h3>
                <p className="text-sm text-muted-foreground">
                  {item.in_library ? m.inLibrary : m.outsideLibrary} · {m.reason}: {item.reason}
                </p>
                {item.change_reason && (
                  <p className="mt-2 text-sm">
                    {m.changeReason}: {item.change_reason}
                  </p>
                )}
              </article>
            ))}
          </div>
        ) : (
          <Empty text={m.noData} />
        )}
      </Section>
      <Section title={m.components}>
        {diagram && design.components.length > 0 && (
          <DesignDiagram {...diagram} kind="architecture" locale={locale} />
        )}
        <div className="space-y-4">
          <div className="space-y-2">
            <h3 className="text-sm font-medium">{m.componentsOnly}</h3>
            {design.components.length ? (
              <div className="space-y-3">
                {design.components.map((component) => (
                  <article key={component.id} className="min-w-0 rounded-lg border border-border p-3">
                    <h3 className="font-medium">{component.name}</h3>
                    <p className="text-sm text-muted-foreground">{component.responsibility}</p>
                  </article>
                ))}
              </div>
            ) : (
              <Empty text={m.noData} />
            )}
          </div>
          <div className="space-y-2">
            <h3 className="text-sm font-medium">{m.connectionsOnly}</h3>
            {design.connections.length ? (
              <div className="space-y-3">
                {design.connections.map((connection) => (
                  <article key={connection.id} className="min-w-0 rounded-lg border border-border p-3">
                    <h3 className="font-medium">
                      {componentNames.get(connection.source) ?? m.noData} →{" "}
                      {componentNames.get(connection.target) ?? m.noData}
                    </h3>
                    <p className="text-sm text-muted-foreground">{connection.description}</p>
                  </article>
                ))}
              </div>
            ) : (
              <Empty text={m.noData} />
            )}
          </div>
        </div>
      </Section>
      <Section title={m.data}>
        {diagram && design.data.length > 0 && <DesignDiagram {...diagram} kind="erd" locale={locale} />}
        {design.data.length ? (
          <div className="space-y-3">
            {design.data.map((table) => (
              <article key={table.id} className="min-w-0 rounded-lg border border-border p-3">
                <h3 className="font-medium">{table.name}</h3>
                {table.fields.length ? (
                  <ul className="mt-2 space-y-1">
                    {table.fields.map((field) => (
                      <li key={field.id} className="break-words text-sm">
                        {field.name}: {field.type}
                        {field.key ? ` · ${m.keys}` : ""}
                      </li>
                    ))}
                  </ul>
                ) : (
                  <p className="mt-2 text-sm text-muted-foreground">{m.noData}</p>
                )}
                {table.relations.length > 0 && (
                  <div className="mt-3 space-y-1 text-sm">
                    {table.relations.map((relation) => (
                      <p key={relation.id}>
                        {m.relations}: {tableNames.get(relation.table) ?? m.noData} · {relation.description}
                      </p>
                    ))}
                  </div>
                )}
              </article>
            ))}
          </div>
        ) : (
          <Empty text={m.noData} />
        )}
      </Section>
      <Section title={m.api}>
        {design.api.length ? (
          <div className="space-y-3">
            {design.api.map((endpoint) => (
              <article key={endpoint.id} className="min-w-0 rounded-lg border border-border p-3">
                <h3 className="break-words font-medium">
                  {endpoint.method} {endpoint.path}
                </h3>
                <p className="mt-1 text-sm">
                  {endpoint.input} → {endpoint.output}
                </p>
                <p className="mt-1 text-sm text-muted-foreground">{endpoint.permission}</p>
              </article>
            ))}
          </div>
        ) : (
          <Empty text={m.noData} />
        )}
      </Section>
      <Section title={m.layout}>
        {design.layout.length ? (
          <div className="space-y-3">
            {design.layout.map((item) => (
              <article key={item.id} className="min-w-0 rounded-lg border border-border p-3">
                <h3 className="break-words font-medium">{item.path}</h3>
                <p className="text-sm text-muted-foreground">{item.responsibility}</p>
              </article>
            ))}
          </div>
        ) : (
          <Empty text={m.noData} />
        )}
      </Section>
      <Section title={m.decisions}>
        {design.decisions.length ? (
          <div className="space-y-3">
            {design.decisions.map((item) => (
              <article key={item.id} className="min-w-0 rounded-lg border border-border p-3">
                <h3 className="font-medium">{item.choice}</h3>
                <p className="mt-1 text-sm">
                  {m.rejected}: {item.alternatives}
                </p>
                <p className="mt-1 text-sm text-muted-foreground">
                  {m.reason}: {item.reason}
                </p>
              </article>
            ))}
          </div>
        ) : (
          <Empty text={m.noData} />
        )}
      </Section>
      <Section title={m.assumptions}>
        {design.assumptions.length ? (
          <ul className="space-y-2">
            {design.assumptions.map((item) => (
              <li key={item.id} className="min-w-0 rounded-lg border border-border p-3">
                {item.text}
              </li>
            ))}
          </ul>
        ) : (
          <Empty text={m.noData} />
        )}
      </Section>
    </div>
  );
}
