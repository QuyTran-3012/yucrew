import type { SystemDesign } from "@/generated/contracts";

const escape = (value: string) =>
  value.replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;");

/** Sơ đồ mẫu chỉ dùng dữ liệu của artifact, không tải tài nguyên bên ngoài. */
export function fixtureDiagram(
  design: SystemDesign,
  kind: "architecture" | "erd",
  locale: "en" | "vi",
): string {
  const nodes =
    kind === "architecture"
      ? design.components.map((item) => ({ id: item.id, name: item.name, detail: item.responsibility }))
      : design.data.map((item) => ({
          id: item.id,
          name: item.name,
          detail: item.fields.map((field) => `${field.name}: ${field.type}`).join(" · "),
        }));
  if (!nodes.length) throw new Error("diagram_no_data");
  const links =
    kind === "architecture"
      ? design.connections.map((link) => ({ from: link.source, to: link.target, label: link.description }))
      : design.data.flatMap((table) =>
          table.relations.map((link) => ({ from: table.id, to: link.table, label: link.description })),
        );
  const y = (id: string) => nodes.findIndex((node) => node.id === id) * 140 + 60;
  const edges = links
    .map(
      (link) =>
        `<line x1="35" y1="${y(link.from)}" x2="35" y2="${y(link.to)}" stroke="var(--muted-foreground)" marker-end="url(#arrow)"><title>${escape(link.label)}</title></line>`,
    )
    .join("");
  const cards = nodes
    .map(
      (node, index) =>
        `<g><rect x="60" y="${index * 140 + 15}" width="570" height="110" rx="12" fill="var(--card)" stroke="var(--border)"/><text x="80" y="${index * 140 + 48}" fill="var(--foreground)">${escape(node.name)}</text><text x="80" y="${index * 140 + 85}" fill="var(--muted-foreground)" font-size="12">${escape(node.detail)}</text></g>`,
    )
    .join("");
  const title =
    locale === "vi"
      ? kind === "architecture"
        ? "Sơ đồ kiến trúc"
        : "Sơ đồ dữ liệu"
      : kind === "architecture"
        ? "Architecture diagram"
        : "Data diagram";
  return `<!doctype html><html lang="${locale}"><meta charset="utf-8"><style>body{margin:0;background:var(--background);font-family:system-ui}svg{width:100%;height:auto}text{font-family:system-ui}</style><svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 650 ${nodes.length * 140}" role="img"><title>${title}</title><defs><marker id="arrow" markerWidth="8" markerHeight="8" refX="4" refY="4" orient="auto"><path d="M0,0 L8,4 L0,8" fill="var(--muted-foreground)"/></marker></defs>${edges}${cards}</svg></html>`;
}
