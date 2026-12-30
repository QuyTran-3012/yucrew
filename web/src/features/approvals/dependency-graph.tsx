"use client";
import { ReactFlow, Handle, Position, type NodeProps } from "@xyflow/react";
import "@xyflow/react/dist/base.css";
import type { Plan } from "@/generated/contracts";
import { useT } from "@/lib/i18n/provider";
function TaskNode({ data }: NodeProps) {
  return (
    <div className="rounded border border-input bg-card px-4 py-3 text-sm text-foreground">
      <Handle type="target" position={Position.Top} className="border-input bg-brand" />
      {typeof data.label === "string" ? data.label : null}
      <Handle type="source" position={Position.Bottom} className="border-input bg-brand" />
    </div>
  );
}
const nodeTypes = { task: TaskNode };
export function DependencyGraph({ plan }: { plan: Plan }) {
  const t = useT();
  return (
    <div
      role="region"
      tabIndex={0}
      aria-label={t("approvals.dependencies")}
      className="h-72 min-w-0 overflow-hidden rounded border border-border bg-sunken"
    >
      <ReactFlow
        nodeTypes={nodeTypes}
        nodes={plan.tasks.map((task, index) => ({
          id: task.key,
          type: "task",
          position: { x: 20, y: index * 90 + 20 },
          data: { label: task.key },
        }))}
        edges={plan.tasks.flatMap((task) =>
          task.depends_on.map((source) => ({
            id: `${source}-${task.key}`,
            source,
            target: task.key,
            style: { stroke: "var(--info)" },
          })),
        )}
        nodesDraggable={false}
        nodesConnectable={false}
        edgesFocusable={false}
        fitView
        proOptions={{ hideAttribution: true }}
        ariaLabelConfig={{
          "node.a11yDescription.default": t("approvals.dependencies"),
          "node.a11yDescription.keyboardDisabled": t("approvals.dependencies"),
        }}
      />
    </div>
  );
}
