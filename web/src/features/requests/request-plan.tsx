"use client";
import { OutsideLibraryList } from "@/features/approvals/outside-library";
import { useCodeLabel } from "@/features/approvals/labels";
import { useLocale, useT } from "@/lib/i18n/provider";
import type { RequestView, StudioSnapshot } from "@/lib/studio-client";

export function RequestPlan({ request, snapshot }: { request: RequestView; snapshot: StudioSnapshot }) {
  const t = useT();
  const label = useCodeLabel();
  const { locale } = useLocale();
  const current = request.plans.at(-1);
  const plan = current?.data;
  const refinement = current?.refinement;
  const acceptance = snapshot.artifacts.findLast(
    (a) => a.data.request_id === request.data.request_id && a.content.kind === "acceptance",
  )?.content;
  const criteria = acceptance?.kind === "acceptance" ? acceptance.value.criteria : [];
  return (
    <>
      <section className="rounded-xl border border-border bg-card p-5">
        <h2 className="text-base font-semibold">{t("requests.plan")}</h2>
        {refinement && (
          <div className="mt-3 text-sm break-words">
            {[...new Set(refinement.pieces.map((p) => p.splitFrom))].map((source) => {
              const pieces = refinement.pieces
                .filter((p) => p.splitFrom === source)
                .map((p) => p.taskKey)
                .join(", ");
              return (
                <p key={source}>
                  {locale === "vi"
                    ? `Manager đã chia ${source} thành ${pieces}. Bạn đã duyệt bản ${refinement.approvedVersion}; mục tiêu, tiêu chí và vùng file không đổi.`
                    : `The Manager split ${source} into ${pieces}. You approved version ${refinement.approvedVersion}; the goal, criteria and file scope remain unchanged.`}
                </p>
              );
            })}
            <details className="mt-2">
              <summary className="cursor-pointer text-link underline">
                {locale === "vi" ? "Xem bản đã duyệt" : "View approved plan"}
              </summary>
              {refinement.approvedPlan.tasks.map((task) => (
                <article key={task.key} className="mt-2 border-t border-border pt-2">
                  <h3 className="font-semibold">
                    {task.key} · {task.title}
                  </h3>
                  <p>
                    {t("requests.files")}: {task.allowed_files.join(", ") || t("noData")}
                  </p>
                  <p>
                    {t("requests.criteria")}:{" "}
                    {task.criteria.map((id) => criteria.find((c) => c.id === id)?.text ?? id).join(", ") ||
                      t("noData")}
                  </p>
                </article>
              ))}
            </details>
          </div>
        )}
        {!plan && <p>{t("requests.noPlan")}</p>}
        {!!plan?.outside_library?.length && (
          <div className="mt-4">
            <OutsideLibraryList items={plan.outside_library} />
          </div>
        )}
        {plan?.tasks.map((task) => (
          <article className="mt-4 border-t border-border pt-4 break-words" key={task.key}>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="font-semibold">
                {task.key} · {task.title}
              </h3>
              <span className="rounded bg-secondary px-2 py-1 text-xs text-muted-foreground">
                {t("requests.risk")}: {label(task.risk)}
              </span>
            </div>
            <p className="mt-1 text-sm text-muted-foreground">{task.goal}</p>
            <dl className="mt-2 grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-sm">
              <dt className="text-muted-foreground">{t("requests.files")}</dt>
              <dd className="min-w-0 rounded border border-border bg-sunken px-2 py-1 font-mono text-xs break-all">
                <code>{task.allowed_files.join(", ") || t("noData")}</code>
              </dd>
              <dt className="text-muted-foreground">{t("requests.tests")}</dt>
              <dd className="min-w-0 rounded border border-border bg-sunken px-2 py-1 font-mono text-xs break-all">
                <code>{task.tests.join(", ") || t("noData")}</code>
              </dd>
              <dt className="text-muted-foreground">{t("requests.criteria")}</dt>
              <dd>
                {task.criteria
                  .map((id) => criteria.find((c) => c.id === id)?.text ?? t("noData"))
                  .join(", ") || t("noData")}
              </dd>
              {task.skills.length > 0 && (
                <>
                  <dt className="text-muted-foreground">{t("requests.skills")}</dt>
                  <dd>{task.skills.map((skill) => `${skill.id} · ${skill.cli}`).join(", ")}</dd>
                </>
              )}
              <dt className="text-muted-foreground">{t("requests.dependencies")}</dt>
              <dd>
                {task.depends_on.length
                  ? task.depends_on.map((key) => `${t("requests.after")} ${key}`).join(", ")
                  : t("requests.noDependency")}
              </dd>
            </dl>
          </article>
        ))}
      </section>
      <section className="rounded-xl border border-border bg-card p-5">
        <h2 className="text-base font-semibold">{t("requests.requirements")}</h2>
        {request.description && <p className="mt-3 text-sm">{request.description}</p>}
        {criteria.length > 0 && (
          <ul className="mt-3 list-disc space-y-2 pl-5 text-sm marker:text-muted-foreground">
            {criteria.map((c) => (
              <li key={c.id}>
                {c.text} ·{" "}
                {c.test
                  ? `${c.test.suite} · ${c.test.test_id}`
                  : c.metric
                    ? `${c.metric.measurement_scope} ${c.metric.comparator} ${c.metric.threshold} ${c.metric.unit}`
                    : c.manual?.observation}{" "}
                · {c.expected}
              </li>
            ))}
          </ul>
        )}
      </section>
    </>
  );
}
