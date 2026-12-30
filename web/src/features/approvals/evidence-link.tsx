import type { ReactNode } from "react";
export function EvidenceLink({ target, children }: { target: string; children: ReactNode }) {
  return (
    <a href={`#${target}`} className="text-link underline">
      {children}
    </a>
  );
}
