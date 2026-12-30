"use client";
import type { ReactNode } from "react";
import { PageTabs } from "@/components/page-tabs";
import { Button } from "@/components/ui/button";
import { useState } from "react";
import { comparisonName } from "@/lib/comparison-key";
import { DesignComments, type CommentObject, type CommentSelection } from "./design-comments";
import { useCodeLabel } from "./labels";
import { useT } from "@/lib/i18n/provider";
import { useStudio } from "@/lib/studio-provider";
import { DesignGallery } from "./qa-evidence";
import { artifact, Empty, Section, TextList, type EvidenceProps } from "./evidence";
export function DesignEvidence({ review, disabled, lead }: EvidenceProps & { lead?: ReactNode }) {
  const [selection, setSelection] = useState<CommentSelection>();
  const [openCount, setOpenCount] = useState<number | null>(null);
  const t = useT();
  const { client, projectId } = useStudio();
  const word = useCodeLabel();
  const spec = artifact(review, "text", "design_spec");
  const tokens = artifact(review, "tokens");
  const prototype = artifact(review, "prototype");
  const check = artifact(review, "design_check");
  const objects: CommentObject[] = [
    ...(prototype?.kind === "prototype"
      ? prototype.value.components.created.map((c) => ({
          kind: "component" as const,
          id: c.name,
          name: c.name,
        }))
      : []),
    ...(tokens?.kind === "tokens"
      ? [...new Set([...Object.keys(tokens.value.used), ...tokens.value.proposed.map((v) => v.name)])].map(
          (name) => ({ kind: "token" as const, id: name, name }),
        )
      : []),
    ...(check?.kind === "design_check"
      ? check.value.screenshots.map((s) => ({
          kind: "screen" as const,
          id: s.comparison_key,
          name: comparisonName(s.comparison_key),
        }))
      : []),
  ];
  const writable = !disabled && !review.gate.closedAt;
  const choose = (kind: CommentObject["kind"], id: string) =>
    setSelection((old) => ({ kind, id, serial: (old?.serial ?? 0) + 1 }));
  const button = (kind: CommentObject["kind"], id: string) =>
    writable && (
      <Button
        variant="link"
        type="button"
        className="underline underline-offset-2"
        aria-label={`${t("approvals.commentButton")} · ${id}`}
        onClick={() => choose(kind, id)}
      >
        {t("approvals.commentButton")}
      </Button>
    );
  return (
    <PageTabs
      label={t("approvals.evidence")}
      request={selection && { tab: "images", serial: selection.serial }}
      tabs={[
        {
          id: "overview",
          label: t("approvals.tabOverview"),
          anchors: ["design-check"],
          content: (
            <>
              {lead}
              <Section title={t("approvals.spec")}>
                {spec?.kind === "text" ? <p className="whitespace-pre-wrap">{spec.value}</p> : <Empty />}
                {prototype?.kind === "prototype" && prototype.value.mode === "static_html" && (
                  <p className="rounded border border-warning bg-warning-surface p-3 text-warning">
                    {t("approvals.staticHtml")}
                  </p>
                )}
              </Section>
              <Section title={t("approvals.designCheck")} id="design-check">
                {check?.kind === "design_check" ? (
                  <>
                    <p>{t(check.value.passed ? "approvals.pass" : "approvals.fail")}</p>
                    <TextList
                      items={[
                        ...check.value.axe.map((a) => `${word(a.impact)} · ${a.rule} · ${a.target}`),
                        ...check.value.console_errors,
                        ...check.value.hardcoded_values.map((v) => `${v.file}:${v.line} · ${v.value}`),
                      ]}
                    />
                  </>
                ) : (
                  <Empty />
                )}
              </Section>
            </>
          ),
        },
        {
          id: "images",
          label: t("approvals.tabImages"),
          anchors: ["design-comments"],
          attention: { count: openCount ?? 0, label: t("approvals.openComments") },
          content: (
            <>
              {" "}
              <Section title={t("approvals.gallery")}>
                {check?.kind === "design_check" ? (
                  <DesignGallery
                    shots={check.value.screenshots}
                    onComment={writable ? (id) => choose("screen", id) : undefined}
                    client={client}
                    projectId={projectId}
                    requestId={review.request.data.request_id}
                  />
                ) : (
                  <Empty />
                )}
              </Section>
              <DesignComments
                projectId={review.gate.projectId}
                requestId={review.gate.requestId}
                digest={review.gate.digest}
                writable={writable}
                objects={objects}
                selection={selection}
                onOpenCount={setOpenCount}
              />
            </>
          ),
        },
        {
          id: "details",
          label: t("approvals.tabDetails"),
          content: (
            <>
              {" "}
              <Section title={t("approvals.tokens")}>
                {tokens?.kind === "tokens" ? (
                  <div className="space-y-4">
                    <h3 className="font-medium">{t("approvals.existing")}</h3>
                    <ul className="space-y-4">
                      {Object.entries(tokens.value.used).map(([name, value]) => (
                        <li key={name}>
                          <p>
                            <code>{name}</code> · <code>{String(value)}</code>
                          </p>
                          {button("token", name)}
                        </li>
                      ))}
                    </ul>
                    <h3 className="font-medium">{t("approvals.proposed")}</h3>
                    <ul className="space-y-4">
                      {tokens.value.proposed.map((token) => (
                        <li key={token.name}>
                          <p>
                            <code>{token.name}</code> · <code>{String(token.value)}</code>
                          </p>
                          <p>{token.why}</p>
                          {button("token", token.name)}
                        </li>
                      ))}
                    </ul>
                  </div>
                ) : (
                  <Empty />
                )}
              </Section>
              <Section title={t("approvals.components")}>
                {prototype?.kind === "prototype" ? (
                  <div className="space-y-4">
                    <h3 className="font-medium">{t("approvals.reused")}</h3>
                    <ul className="space-y-4">
                      {prototype.value.components.reused.map((name) => (
                        <li key={name}>
                          <p>{name}</p>
                        </li>
                      ))}
                    </ul>
                    <h3 className="font-medium">{t("approvals.created")}</h3>
                    <ul className="space-y-4">
                      {prototype.value.components.created.map((c) => (
                        <li key={c.path}>
                          <p>
                            {c.name} · {c.path}
                          </p>
                          {button("component", c.name)}
                        </li>
                      ))}
                    </ul>
                  </div>
                ) : (
                  <Empty />
                )}
              </Section>
            </>
          ),
        },
      ]}
    />
  );
}
