import { comparisonName } from "@/lib/comparison-key";
import { useEffect, useRef, type ReactNode } from "react";
import { useT } from "@/lib/i18n/provider";
import { Sha } from "@/components/sha";
import { useCodeLabel } from "./labels";
import { TextList, reviewedPlan, artifact, type ReviewData } from "./evidence";
function difference(before: unknown, after: unknown) {
  return JSON.stringify(before) !== JSON.stringify(after);
}
const signed = (sign: string, items: readonly string[]) =>
  items.map((item, i) => (
    <span key={i}>
      {sign} <span>{item}</span>
    </span>
  ));
export function RevisionChanges({ before, after }: { before: ReviewData; after: ReviewData }) {
  const t = useT();
  const label = useCodeLabel();
  const focus = useRef<HTMLElement>(null);
  useEffect(() => {
    if (!document.querySelector('[role="dialog"]')) focus.current?.focus();
  }, []);
  const added: string[] = [];
  const removed: string[] = [];
  const modified: ReactNode[] = [];
  function compare(name: string, old: unknown, next: unknown) {
    if (!difference(old, next)) return;
    if (Array.isArray(old) && Array.isArray(next) && [...old, ...next].every((v) => typeof v === "string")) {
      modified.push(name);
      sets(name, old, next);
    } else if (
      (old === null || ["string", "number", "boolean"].includes(typeof old)) &&
      (next === null || ["string", "number", "boolean"].includes(typeof next))
    ) {
      if (typeof old === "string" && typeof next === "string" && (old.length > 300 || next.length > 300)) {
        modified.push(name);
        sets(name, old.split("\n"), next.split("\n"));
      } else {
        const value = (v: unknown) =>
          typeof v === "string" && /^[a-f0-9]{40,}$/i.test(v) ? v.slice(0, 7) : String(v);
        modified.push(
          <>
            <span>{name}</span>: {value(old)} → {value(next)}
          </>,
        );
      }
    } else modified.push(name);
  }
  function sets(name: string, old: readonly string[], next: readonly string[]) {
    added.push(...next.filter((v) => !old.includes(v)).map((v) => `${name} · ${v}`));
    removed.push(...old.filter((v) => !next.includes(v)).map((v) => `${name} · ${v}`));
  }
  if (before.gate.gate === "plan") {
    const old = reviewedPlan(before)?.data;
    const next = reviewedPlan(after)?.data;
    if (old && next) {
      for (const [key, value] of Object.entries(old)) {
        if (key !== "tasks")
          compare(label(key), value, Object.entries(next).find(([name]) => name === key)?.[1]);
      }
      for (const task of old.tasks) {
        const latest = next.tasks.find((row) => row.key === task.key);
        if (!latest) {
          removed.push(`${task.key} · ${task.title}`);
          continue;
        }
        for (const [field, value] of Object.entries(task))
          if (field !== "key")
            compare(
              `${task.key} · ${label(field)}`,
              value,
              Object.entries(latest).find(([name]) => name === field)?.[1],
            );
      }
      added.push(
        ...next.tasks
          .filter((task) => !old.tasks.some((row) => row.key === task.key))
          .map((task) => `${task.key} · ${task.title}`),
      );
      sets(
        t("approvals.files"),
        old.tasks.flatMap((task) => task.allowed_files),
        next.tasks.flatMap((task) => task.allowed_files),
      );
    }
  } else if (before.gate.gate === "design") {
    for (const kind of ["tokens", "prototype", "design_check"] as const) {
      const old = artifact(before, kind);
      const next = artifact(after, kind);
      if (kind === "tokens" && old?.kind === "tokens" && next?.kind === "tokens") {
        for (const name of new Set([...Object.keys(old.value.used), ...Object.keys(next.value.used)]))
          compare(`${t("approvals.tokens")} · ${name}`, old.value.used[name], next.value.used[name]);
        for (const name of new Set([
          ...old.value.proposed.map((v) => v.name),
          ...next.value.proposed.map((v) => v.name),
        ]))
          compare(
            `${t("approvals.proposed")} · ${name}`,
            old.value.proposed.find((v) => v.name === name),
            next.value.proposed.find((v) => v.name === name),
          );
      } else if (old?.kind === "prototype" && next?.kind === "prototype")
        compare(t("approvals.components"), old.value.components, next.value.components);
      else if (old?.kind === "design_check" && next?.kind === "design_check") {
        for (const name of new Set([
          ...old.value.screenshots.map((v) => v.comparison_key),
          ...next.value.screenshots.map((v) => v.comparison_key),
        ]))
          compare(
            `${t("approvals.images")} · ${comparisonName(name)}`,
            old.value.screenshots.find((v) => v.comparison_key === name)?.sha256,
            next.value.screenshots.find((v) => v.comparison_key === name)?.sha256,
          );
      } else compare(label(kind), old, next);
    }
    compare(
      t("approvals.spec"),
      artifact(before, "text", "design_spec"),
      artifact(after, "text", "design_spec"),
    );
  } else {
    const old = artifact(before, "pr");
    const next = artifact(after, "pr");
    compare(
      t("approvals.head"),
      old?.kind === "pr" ? old.value.head_sha : before.request.headSha,
      next?.kind === "pr" ? next.value.head_sha : after.request.headSha,
    );
    const oldDiff = before.snapshot.diffs.findLast(
      (d) => d.requestId === before.request.data.request_id && d.headSha === before.request.headSha,
    );
    const newDiff = after.snapshot.diffs.findLast(
      (d) => d.requestId === after.request.data.request_id && d.headSha === after.request.headSha,
    );
    sets(t("approvals.files"), oldDiff?.files ?? [], newDiff?.files ?? []);
    compare(t("approvals.diff"), oldDiff?.text, newDiff?.text);
    const checks = (review: ReviewData) =>
      review.snapshot.prChecks.filter(
        (c) => c.requestId === review.request.data.request_id && c.headSha === review.request.headSha,
      );
    for (const c of checks(after))
      compare(
        `${t("approvals.checks")} · ${label(c.code)}`,
        checks(before).find((old) => old.code === c.code)?.passed,
        c.passed,
      );
    for (const kind of ["verify", "security", "review", "browser_qa", "evidence"] as const)
      compare(label(kind), artifact(before, kind), artifact(after, kind));
  }
  if (before.gate.state !== after.gate.state) modified.push(t("approvals.statusField"));
  return (
    <section
      ref={focus}
      tabIndex={-1}
      aria-label={t("approvals.changed")}
      className="max-h-80 space-y-3 overflow-auto rounded-lg border border-warning bg-card p-4 text-sm"
    >
      <h2 className="text-xl font-semibold">{t("approvals.changed")}</h2>
      <p>
        {t("approvals.revision")}: {before.gate.targetRevision} → {after.gate.targetRevision}
      </p>
      <div className="flex flex-wrap items-center gap-2 [&_span.inline-flex]:items-center [&_code]:self-center">
        {t("approvals.digest")}: <Sha value={before.gate.digest} /> → <Sha value={after.gate.digest} />
      </div>
      {before.gate.gate === "pr" && (
        <p>
          {t("approvals.head")}: <Sha value={before.request.headSha} /> →{" "}
          <Sha value={after.request.headSha} />
        </p>
      )}
      <h3 className="font-medium">{t("approvals.added")}</h3>
      <TextList items={signed("+", added)} />
      <h3 className="font-medium">{t("approvals.removed")}</h3>
      <TextList items={signed("−", removed)} />
      <h3 className="font-medium">{t("approvals.modified")}</h3>
      <TextList items={modified} />
    </section>
  );
}
