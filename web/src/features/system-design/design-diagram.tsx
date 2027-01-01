"use client";

import { useEffect, useState } from "react";
import type { StudioClient } from "@/lib/studio-client";
import { messages, type SystemDesignLocale } from "./messages";

// Áp dụng cả cho srcdoc: header HTTP của lần fetch không bảo vệ tài liệu nhúng.
const csp =
  "default-src 'none'; script-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src data:; connect-src 'none'; frame-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'; navigate-to 'none'";

function frameTheme() {
  const style = getComputedStyle(document.documentElement);
  return ["background", "card", "border", "foreground", "muted-foreground"]
    .map(
      (name) =>
        `--${name}:${style.getPropertyValue(`--${name}`).trim() || (name.includes("foreground") ? "CanvasText" : "Canvas")}`,
    )
    .join(";");
}

export type DiagramSource = { client: StudioClient; projectId: string; artifactId: string };
type Props = DiagramSource & { kind: "architecture" | "erd"; locale: SystemDesignLocale };

export function DesignDiagram(props: Props) {
  // Đổi bản thiết kế, project hoặc ngôn ngữ thì bỏ ngay HTML cũ trong lúc tải.
  return <Drawing key={`${props.projectId}:${props.artifactId}:${props.kind}:${props.locale}`} {...props} />;
}

function Drawing({ client, projectId, artifactId, kind, locale }: Props) {
  const [result, setResult] = useState<{ html: string } | { error: string } | null>(null);
  const m = messages[locale];
  useEffect(() => {
    let active = true;
    client.designDiagram(projectId, artifactId, kind, locale).then(
      (html) => {
        if (active) setResult({ html });
      },
      (error: unknown) => {
        if (active) setResult({ error: error instanceof Error ? error.message : "diagram_failed" });
      },
    );
    return () => {
      active = false;
    };
  }, [client, projectId, artifactId, kind, locale]);
  const failures: Record<string, string> = {
    diagram_timeout: m.diagramTimeout,
    diagram_too_large: m.diagramTooLarge,
    diagram_image_missing: m.diagramMissing,
    diagram_busy: m.diagramBusy,
    diagram_no_data: m.noData,
  };
  const failure =
    result && "error" in result ? (failures[result.error] ?? m.diagramUnavailable) : m.diagramUnavailable;
  const title = kind === "architecture" ? m.architectureDiagram : m.dataDiagram;
  return (
    <div className="min-w-0 space-y-2">
      <h3 className="text-sm font-medium">{title}</h3>
      {result && "html" in result ? (
        <iframe
          title={title}
          sandbox=""
          referrerPolicy="no-referrer"
          className="h-96 w-full rounded-lg border border-border bg-background"
          srcDoc={`<!doctype html><meta http-equiv="Content-Security-Policy" content="${csp}"><style>:root{${frameTheme()}}</style>${result.html}`}
        />
      ) : (
        <p role="status" className="text-sm text-muted-foreground">
          {!result ? m.drawing : `${failure} ${m.diagramFallback}`}
        </p>
      )}
    </div>
  );
}
