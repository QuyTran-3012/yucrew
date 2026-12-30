"use client";
import { useState } from "react";
import { ReactFlow, Background } from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import type { BootstrapDiff, BootstrapInput, BootstrapPreview } from "@/lib/studio-client";
import { Card } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { CopyButton } from "@/components/copy-button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import type { messages } from "./messages";
import { useLocale } from "@/lib/i18n/provider";
import { formatTokens } from "@/lib/format";
import { FileTree } from "./file-tree";
type Props = {
  preview: { input: BootstrapInput; result: BootstrapPreview };
  outdated: boolean;
  selected: string | null;
  setSelected: (value: string) => void;
  diff: BootstrapDiff | null;
  keep: () => void;
  t: (typeof messages)["en" | "vi"];
};
export function ProjectPreview({ preview, outdated, selected, setSelected, diff, keep, t }: Props) {
  const { locale } = useLocale();
  const [tab, setTab] = useState("files");
  const file = preview.result.files.find((item) => item.path === selected);
  function reason(code: string | null) {
    return code && code in t.reasons ? t.reasons[code as keyof typeof t.reasons] : code;
  }
  return (
    <Card className="space-y-4 min-w-0 break-words">
      {outdated && (
        <p role="status" className="rounded-md bg-secondary p-3 font-medium">
          {t.outdated}
        </p>
      )}
      <p role="status" className="rounded-md border border-border bg-secondary p-3 text-sm">
        {preview.result.creation === "off" ? t.off : t.available}
      </p>
      <p>
        {preview.result.digest.slice(0, 12)} <CopyButton value={preview.result.digest} />
      </p>
      <Button variant="outline" type="button" onClick={keep}>
        {t.keep}
      </Button>
      <Tabs value={tab === "compare" && !diff ? "files" : tab} onValueChange={setTab}>
        <TabsList className="flex flex-wrap gap-1">
          {(["files", "structure", "permissions", "plan"] as const).map((key) => (
            <TabsTrigger key={key} value={key}>
              {t[key]}
            </TabsTrigger>
          ))}
          {diff && <TabsTrigger value="compare">{t.compare}</TabsTrigger>}
        </TabsList>
        <TabsContent value="files">
          <h2 className="text-lg font-semibold">{t.files}</h2>
          <div className="grid gap-4 xl:grid-cols-2">
            <div className="max-h-80 overflow-auto rounded-md border border-border p-2">
              <FileTree files={preview.result.files} select={setSelected} selected={selected} />
            </div>
            <div className="min-w-0">
              <p className="break-all font-medium">{file?.path}</p>
              {file && (
                <p className="text-sm text-muted-foreground">
                  {formatTokens(file.size, locale)} B {file.reason && `— ${reason(file.reason)}`}
                </p>
              )}
              <pre className="whitespace-pre-wrap break-all max-h-80 overflow-auto">
                {file ? (file.content ?? t.noContent) : t.selectFile}
              </pre>
            </div>
          </div>
        </TabsContent>
        <TabsContent value="structure">
          <h2 className="text-lg font-semibold">{t.structure}</h2>
          <div className="mb-3 h-64 rounded-md border border-border">
            <ReactFlow
              nodes={preview.result.diagram.nodes.map((n, i) => ({
                id: n,
                position: { x: (i % 2) * 220, y: Math.floor(i / 2) * 90 },
                data: { label: n },
                style: {
                  background: "var(--card)",
                  color: "var(--card-foreground)",
                  border: "1px solid var(--border)",
                  borderRadius: 6,
                  width: 190,
                },
              }))}
              edges={preview.result.diagram.edges.map((e, i) => ({
                id: String(i),
                source: e.source,
                target: e.target,
              }))}
              proOptions={{ hideAttribution: true }}
              nodesDraggable={false}
              nodesConnectable={false}
              fitView
            >
              <Background />
            </ReactFlow>
          </div>
          <ul>
            {preview.result.diagram.nodes.map((n) => (
              <li key={n}>{n}</li>
            ))}
            {preview.result.diagram.edges.map((e) => (
              <li key={`${e.source}-${e.target}`}>
                {e.source} → {e.target}
              </li>
            ))}
            {preview.result.diagram.forbidden.map((b) => (
              <li key={b.from}>
                {b.may_not_import.map((target) => (
                  <p key={target}>
                    {b.from} {t.forbidden} {target}.
                  </p>
                ))}
                {b.isolate_children && (
                  <p>
                    {t.children} {b.from} {t.isolated}
                  </p>
                )}
              </li>
            ))}
          </ul>
        </TabsContent>
        <TabsContent value="permissions">
          <h2 className="text-lg font-semibold">{t.permissions}</h2>
          {(["hosts", "commands", "rules", "skills", "github"] as const).map((kind) => (
            <div key={kind}>
              <h3 className="mt-4 font-semibold">{t[kind]}</h3>
              <ul>
                {preview.result.permissions[kind].map((p, i) => (
                  <li key={i}>
                    {"value" in p ? p.value : `${p.name}: ${p.argv.join(" ")}`} — {reason(p.reason)}
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </TabsContent>
        <TabsContent value="plan">
          <h2 className="text-lg font-semibold">{t.plan}</h2>
          {preview.result.plan.map((task) => (
            <div key={task.key}>
              <h3 className="mt-4 font-semibold">{task.title}</h3>
              <p className="break-all">
                {t.files}: {task.allowedFiles.slice(0, 8).join(", ")}
              </p>
              {task.allowedFiles.length > 8 && (
                <details>
                  <summary>
                    {t.moreFiles} ({task.allowedFiles.length - 8})
                  </summary>
                  <p className="break-all">{task.allowedFiles.slice(8).join(", ")}</p>
                </details>
              )}
              <p>
                {t.dependencies}: {task.dependencies.join(", ") || t.none}
              </p>
              <p>
                {t.checks}: {task.checks.join(", ")}
              </p>
            </div>
          ))}
        </TabsContent>
        {diff && (
          <TabsContent value="compare">
            <h2 className="text-lg font-semibold">{t.compare}</h2>
            {Object.values(diff).every((items) => items.length === 0) && <p>{t.noDifference}</p>}
            {(["added", "removed", "changed", "commands", "hosts", "rules", "skills"] as const).map(
              (k) =>
                diff[k].length > 0 && (
                  <div key={k}>
                    <h3 className="mt-4 font-semibold">{t[k]}</h3>
                    <ul>
                      {diff[k].map((v) => (
                        <li key={v}>{v}</li>
                      ))}
                    </ul>
                  </div>
                ),
            )}
          </TabsContent>
        )}
      </Tabs>
    </Card>
  );
}
