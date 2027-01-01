"use client";
import { DesignView } from "@/features/system-design/design-view";
import { DesignGallery, QaEvidence } from "@/features/approvals/qa-evidence";
import type { StudioClient } from "@/lib/studio-client";
import { Sha } from "@/components/sha";
import { libraryText } from "./messages";
import { useLocale, useT } from "@/lib/i18n/provider";
import type { ArtifactData } from "@/lib/studio-client";

function List({ items }: { items: string[] }) {
  return (
    <ul className="list-disc space-y-1 pl-5 break-all">
      {items.map((item, index) => (
        <li key={index}>{item}</li>
      ))}
    </ul>
  );
}
function tokenText(value: unknown, missing: string): string {
  if (value === null || value === undefined) return missing;
  if (Array.isArray(value)) return value.map((child) => tokenText(child, missing)).join(", ");
  if (typeof value === "object")
    return Object.entries(value)
      .map(([key, child]) => `${key}: ${tokenText(child, missing)}`)
      .join(" · ");
  return String(value);
}
export function ArtifactContent({
  content,
  artifactKind,
  artifactId,
  client = null,
  projectId = "",
  requestId = "",
}: {
  content: ArtifactData;
  artifactKind?: string;
  artifactId?: string;
  client?: StudioClient | null;
  projectId?: string;
  requestId?: string;
}) {
  const t = useT();
  const { locale } = useLocale();
  const m = libraryText[locale];
  if (artifactKind === "screenshots")
    return (
      <p>
        {locale === "vi"
          ? "Xem kết quả Browser QA để biết thông tin ảnh."
          : "See the Browser QA result for information about images."}
      </p>
    );
  switch (content.kind) {
    case "intake_facts":
      return <p>{content.value.reason}</p>;
    case "system_design":
      return (
        <DesignView
          design={content.value}
          locale={locale}
          diagram={client && artifactId ? { client, projectId, artifactId } : undefined}
        />
      );
    case "system_design_review":
      return <List items={content.value.findings.map((item) => `${item.reason} · ${item.suggestion}`)} />;
    case "text":
      return <pre className="whitespace-pre-wrap break-all">{content.value}</pre>;
    case "plan":
      return (
        <ul className="space-y-2">
          {content.value.tasks.map((task) => (
            <li key={task.key}>
              <strong>
                {task.key} · {task.title}
              </strong>
              <p>{task.goal}</p>
              <p>{t("runs.files")}</p>
              <List items={task.allowed_files} />
            </li>
          ))}
        </ul>
      );
    case "acceptance":
      return (
        <List
          items={content.value.criteria.map((criterion) => `${criterion.text} · ${criterion.expected}`)}
        />
      );
    case "verify":
      return (
        <>
          <p>{content.value.passed ? t("runs.passed") : t("runs.failed")}</p>
          <h4>{t("runs.suites")}</h4>
          <List
            items={content.value.suites.map(
              (suite) =>
                `${t("runs.passed")}: ${suite.passed} · ${t("runs.failed")}: ${suite.failed} · ${t("runs.executed")}: ${suite.executed} · ${t("runs.skipped")}: ${suite.skipped}`,
            )}
          />
          {content.value.library?.length || content.value.library_omitted?.length ? (
            <section className="space-y-2 break-words">
              <h4>{m.checks}</h4>
              {content.value.library?.map((check, index) => (
                <div key={`${check.id}-${index}`} className="space-y-1">
                  <p>
                    <strong>{check.id}</strong> · {m.mode}: {m[check.mode]}
                  </p>
                  <p>{m.states[check.state] ?? m.unknown}</p>
                  <ul>
                    {check.findings.map((finding, i) => (
                      <li key={i}>
                        {finding.rule} · {finding.path}:{finding.line} · {finding.new ? m.new : m.existing}
                      </li>
                    ))}
                  </ul>
                  {check.omitted > 0 && (
                    <p>
                      {m.findingsOmitted}: {check.omitted}
                    </p>
                  )}
                </div>
              ))}
              {!!content.value.library_omitted?.length && (
                <>
                  <h4>{m.omitted}</h4>
                  <ul>
                    {content.value.library_omitted.map((item, i) => (
                      <li key={i}>
                        {item.id} ·{" "}
                        {Object.hasOwn(m.reasons, item.reason)
                          ? m.reasons[item.reason as keyof typeof m.reasons]
                          : m.unknown}
                      </li>
                    ))}
                  </ul>
                </>
              )}
            </section>
          ) : null}
          <h4>{t("runs.commands")}</h4>
          <List
            items={content.value.commands.map(
              (command) =>
                `${command.cmd} · ${t("runs.exit")}: ${command.exit_code ?? t("noData")}${command.duration_s === null ? "" : ` · ${command.duration_s}s`}\n${command.output_tail}`,
            )}
          />
        </>
      );
    case "browser_qa":
      return <QaEvidence qa={content.value} client={client} projectId={projectId} requestId={requestId} />;
    case "design_check":
      return (
        <>
          <p>{content.value.passed ? t("runs.passed") : t("runs.failed")}</p>
          <DesignGallery
            shots={content.value.screenshots}
            client={client}
            projectId={projectId}
            requestId={requestId}
          />
          <List
            items={[
              ...content.value.hardcoded_values.map((v) => `${v.file}:${v.line} · ${v.value}`),
              ...content.value.console_errors,
            ]}
          />
        </>
      );
    case "security":
      return (
        <>
          <p>{content.value.passed ? t("runs.passed") : t("runs.failed")}</p>
          <List
            items={content.value.findings.map(
              (f) =>
                `${t(`runs.severity.${f.severity}`)} · ${f.file}:${f.line} · ${f.rule} · ${t(`runs.finding.${f.status}`)}`,
            )}
          />
          <p>{content.value.llm_notes}</p>
        </>
      );
    case "review":
      return (
        <>
          <p>{content.value.verdict === "approve" ? t("runs.approved") : t("runs.changesRequested")}</p>
          <List
            items={[
              ...content.value.must_fix.map((v) => `${v.task_key} · ${v.file}: ${v.problem} · ${v.fix}`),
              ...content.value.follow_up.map((v) => `${v.title} · ${v.why}`),
            ]}
          />
        </>
      );
    case "evidence":
      return (
        <>
          <List
            items={content.value.criteria.map(
              (v) => `${v.task_keys.join(", ")} · ${t(`runs.result.${v.result}`)}`,
            )}
          />
          <p>
            {t("runs.baseline")}: <Sha value={content.value.base_sha} />
          </p>
          <p>
            {t("runs.actual")}: <Sha value={content.value.head_sha} />
          </p>
        </>
      );
    case "pr":
      return (
        <>
          <p>
            #{content.value.number} · {content.value.repo} · {content.value.branch}
          </p>
          <p>
            {t("runs.baseline")}: <Sha value={content.value.base_sha} />
          </p>
          <p>
            {t("runs.actual")}: <Sha value={content.value.head_sha} />
          </p>
        </>
      );
    case "repro":
      return (
        <>
          <p>
            {content.value.file} · {content.value.command} · {t("runs.exit")}: {content.value.exit_code}
          </p>
          <pre className="whitespace-pre-wrap break-all">
            {content.value.failure_signature}
            {"\n"}
            {content.value.output_tail}
          </pre>
          <Sha value={content.value.test_sha256} />
        </>
      );
    case "handoff":
      return (
        <>
          <p>{content.value.task_key}</p>
          <List
            items={[
              ...content.value.changed_files,
              ...content.value.tests_added,
              ...content.value.decisions,
              ...content.value.open_questions,
            ]}
          />
        </>
      );
    case "context_pack":
      return (
        <>
          <p>{content.value.summary}</p>
          <List items={content.value.tree} />
          <Sha value={content.value.base_sha} />
        </>
      );
    case "tokens":
      return (
        <>
          <List
            items={content.value.proposed.map(
              (v) => `${v.name}: ${tokenText(v.value, t("noData"))} · ${v.why}`,
            )}
          />
          <List
            items={Object.entries(content.value.used).map(([k, v]) => `${k}: ${tokenText(v, t("noData"))}`)}
          />
          <Sha value={content.value.digest} />
        </>
      );
    case "prototype":
      return (
        <>
          <List
            items={[
              ...content.value.states,
              ...content.value.preview_urls,
              ...content.value.components.reused,
              ...content.value.components.created.map((v) => `${v.name} · ${v.path}`),
              ...content.value.changes.map((v) => `${v.task_key} · ${v.path}`),
            ]}
          />
          <Sha value={content.value.patch_sha256} />
        </>
      );
    default: {
      const exhaustive: never = content;
      return exhaustive;
    }
  }
}
