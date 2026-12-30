"use client";
import { useEffect, useState } from "react";
import Link from "next/link";
import type { components } from "@/generated/api";
import { AsyncState } from "@/components/async-state";
import { PageHeader } from "@/components/page-header";
import { StatusBadge } from "@/components/status-badge";
import { Select, SelectField } from "@/components/ui/select";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useLoad } from "@/features/evaluations/parts";
import { useLocale, useT } from "@/lib/i18n/provider";
import { useStudio } from "@/lib/studio-provider";
import { resolveStages, stageLabel } from "@/lib/registry";
import { stackName } from "@/features/library/names";
import { SkillAdd } from "./skill-add";
import { conditionSentence, messages } from "./messages";
type Skill = components["schemas"]["SkillPageSkillView"];
type Page = components["schemas"]["SkillPageView"];

export function Skills() {
  const { client } = useStudio();
  const { locale } = useLocale();
  const m = messages[locale];
  const t = useT();
  const [project, setProject] = useState("");
  const [view, setView] = useState("stage");
  useEffect(() => {
    const update = () =>
      setView(new URLSearchParams(window.location.search).get("view") === "stack" ? "stack" : "stage");
    update();
    window.addEventListener("popstate", update);
    return () => window.removeEventListener("popstate", update);
  }, []);
  const projects = useLoad(client ? "skills-projects" : null, () => client!.listProjects());
  const data = useLoad(client ? `skills:${project}` : null, () => client!.skills(project || null));
  const page = data.data?.kind === "done" ? data.data.value : null;
  const order = resolveStages(
    "bugfix",
    { touches_ui: true, touches_backend: true, has_approved_baseline: false },
    ["task"],
  ).map((s) => s.stageId as string);
  const stages = [...(page?.stages ?? [])].sort((a, b) => {
    const rank = (id: string) => {
      const index = order.indexOf(id);
      return index < 0 ? order.length : index;
    };
    return rank(a.id) - rank(b.id);
  });
  const changeView = (value: string) => {
    const params = new URLSearchParams(window.location.search);
    params.set("view", value);
    window.history.pushState(null, "", `${window.location.pathname}?${params}`);
    setView(value);
  };
  return (
    <Tabs value={view} onValueChange={changeView} className="min-w-0 space-y-6">
      <PageHeader title={t("skills")} description={m.intro} />
      <div className="flex flex-wrap items-end justify-between gap-4">
        <TabsList aria-label={t("skills")}>
          <TabsTrigger value="stage">{m.stage}</TabsTrigger>
          <TabsTrigger value="stack">{m.stack}</TabsTrigger>
        </TabsList>
        <SelectField label={m.project} layout="inline">
          <Select value={project} onChange={(e) => setProject(e.target.value)}>
            <option value="">{m.all}</option>
            {projects.data?.map((p) => (
              <option key={p.projectId} value={p.projectId}>
                {p.name}
              </option>
            ))}
          </Select>
        </SelectField>
      </div>
      {projects.error && (
        <div role="alert">
          {m.unknown}{" "}
          <button className="underline" onClick={projects.reload}>
            {t("retry")}
          </button>
        </div>
      )}
      {!page && (
        <>
          <TabsContent value="stage" />
          <TabsContent value="stack" />
        </>
      )}
      <AsyncState status={data.error ? "error" : data.data ? "ready" : "loading"} onRetry={data.reload}>
        {data.data && data.data.kind !== "done" && <p role="alert">{t("permission_denied")}</p>}
        {page && (
          <>
            <SkillAdd
              stages={stages.filter((s) => s.usesAi)}
              projects={projects.data ?? []}
              onAdded={data.reload}
            />
            <TabsContent value="stage">
              {stages.length === 0 && <p role="status">{m.empty}</p>}
              {
                <div className="grid min-w-0 items-start gap-4 lg:grid-cols-2">
                  {stages
                    .filter((s) => s.usesAi && s.skillIds.length > 0)
                    .map((stage) => (
                      <section
                        key={stage.id}
                        className="min-w-0 space-y-4 rounded-xl border border-border bg-card p-4 wrap-anywhere"
                      >
                        <div className="flex flex-wrap justify-between gap-2">
                          <h2 className="font-semibold">{stageLabel(stage.id, locale)}</h2>
                          <Link
                            className="underline"
                            aria-label={`${m.edit} ${stageLabel(stage.id, locale)}`}
                            href={`/workspace/agents?stage=${encodeURIComponent(stage.id)}`}
                          >
                            {m.edit}
                          </Link>
                        </div>
                        {stage.skillIds.length ? (
                          stage.skillIds.map((id) => {
                            const skill = page.skills.find((s) => s.id === id);
                            return skill ? (
                              <SkillRow
                                key={id}
                                skill={skill}
                                stageId={stage.id}
                                page={page}
                                locale={locale}
                                projects={projects.data ?? []}
                              />
                            ) : null;
                          })
                        ) : (
                          <p>{m.empty}</p>
                        )}
                      </section>
                    ))}
                </div>
              }
            </TabsContent>
            <TabsContent value="stack">
              {
                <div className="grid min-w-0 items-start gap-4 lg:grid-cols-2">
                  {[
                    ...page.stacks.map((s) => ({ name: stackName(s.id), ids: s.skillIds })),
                    {
                      name: m.conditional,
                      ids: page.skills
                        .filter(
                          (s) =>
                            s.uses.some((u) => u.state !== "unused" && u.state !== "always") &&
                            !page.stacks.some((stack) => stack.skillIds.includes(s.id)),
                        )
                        .map((s) => s.id),
                    },
                    {
                      name: m.always,
                      ids: page.skills
                        .filter((s) => s.uses.some((u) => u.state === "always"))
                        .map((s) => s.id),
                    },
                  ].map((group) => (
                    <section
                      key={group.name}
                      className="min-w-0 space-y-4 rounded-xl border border-border bg-card p-4 wrap-anywhere"
                    >
                      <h2 className="font-semibold">{group.name}</h2>
                      {group.ids.length === 0 && <p>{m.empty}</p>}
                      {group.ids.map((id) => {
                        const skill = page.skills.find((s) => s.id === id);
                        return skill?.uses
                          .filter(
                            (u) => u.state !== "unused" && (group.name !== m.always || u.state === "always"),
                          )
                          .map((u) => (
                            <SkillRow
                              key={`${id}:${u.stageId}`}
                              skill={skill}
                              stageId={u.stageId}
                              page={page}
                              projects={projects.data ?? []}
                              locale={locale}
                              showStage
                            />
                          ));
                      })}
                    </section>
                  ))}
                </div>
              }
            </TabsContent>
            {view === "stage" && stages.some((s) => s.usesAi && !s.skillIds.length) && (
              <p className="text-muted-foreground">
                {m.empty}:{" "}
                {stages
                  .filter((s) => s.usesAi && !s.skillIds.length)
                  .map((s) => stageLabel(s.id, locale))
                  .join(", ")}
                .
              </p>
            )}
            <p className="text-muted-foreground">
              {m.noAi}:{" "}
              {stages
                .filter((s) => !s.usesAi)
                .map((s) => stageLabel(s.id, locale))
                .join(", ") || m.unknown}
              .
            </p>
            <section className="space-y-2 rounded-xl border border-border bg-card p-4">
              <h2 className="font-semibold">{m.rules}</h2>
              <p className="hidden text-sm text-muted-foreground sm:block">{m.precedence}</p>
              <p className="text-sm text-muted-foreground sm:hidden">{m.precedenceMobile}</p>
              <p className="hidden flex-wrap gap-2 sm:flex">
                {m.order.map((item, i) => (
                  <span key={item}>
                    {i > 0 && <span aria-hidden="true">→ </span>}
                    {item}
                  </span>
                ))}
              </p>
              <ol className="list-inside list-decimal sm:hidden">
                {m.order.map((item) => (
                  <li key={item}>{item}</li>
                ))}
              </ol>
            </section>
            <section className="space-y-2 rounded-xl border border-border bg-card p-4">
              <h2 className="font-semibold">{m.unused}</h2>
              {page.skills.flatMap((skill) =>
                skill.uses
                  .filter((u) => u.state === "unused")
                  .map((u) => (
                    <div className="wrap-anywhere" key={`${skill.id}:${u.stageId}`}>
                      <strong>{skill.id}</strong> · {stageLabel(u.stageId, locale)}
                      <p>{m.unusedWhy}</p>
                    </div>
                  )),
              )}
            </section>
          </>
        )}
      </AsyncState>
    </Tabs>
  );
}
function SkillRow({
  skill,
  stageId,
  page,
  locale,
  showStage = false,
  projects,
}: {
  skill: Skill;
  stageId: string;
  page: Page;
  locale: "en" | "vi";
  showStage?: boolean;
  projects: { projectId: string; name: string }[];
}) {
  const m = messages[locale];
  const scope = skill.scope;
  const use = skill.uses.find((u) => u.stageId === stageId);
  const state = page.project?.stages
    .find((s) => s.stageId === stageId)
    ?.skills.find((s) => s.id === skill.id);
  const reason = state?.reason;
  const why =
    reason === "deps_any" || reason === "signals_any" || reason === "replaced_by_repo"
      ? m[reason]
      : reason === "unavailable"
        ? m.missing
        : reason === "unused"
          ? m.unusedWhy
          : state?.state === "on"
            ? m.onWhy
            : state?.state === "depends"
              ? m.dependsWhy
              : m.unknown;
  return (
    <article className="min-w-0 space-y-1 border-t border-border pt-3 wrap-anywhere">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <strong>{skill.id}</strong>
        <div className="flex flex-wrap gap-2">
          {!skill.available && <StatusBadge code="unknown" label={m.unavailable} />}
          {state && (
            <StatusBadge
              code={state.state === "on" ? "ready" : state.state === "depends" ? "running" : "disabled"}
              label={m[state.state]}
            />
          )}
        </div>
      </div>
      {showStage && <p>{stageLabel(stageId, locale)}</p>}
      {scope && (
        <p>
          {locale === "vi" ? "Phạm vi" : "Scope"}:{" "}
          {scope?.place === "aegisflow" && scope.projects === "all"
            ? locale === "vi"
              ? "Toàn bộ YuCrew"
              : "All of YuCrew"
            : scope?.place === "aegisflow" && Array.isArray(scope.projects)
              ? scope.projects
                  .map((id) =>
                    projects.find((p) => p.projectId === id)?.name
                      ? projects.find((p) => p.projectId === id)?.name
                      : locale === "vi"
                        ? "Project đã chọn"
                        : "Selected project",
                  )
                  .join(", ")
              : scope?.place === "repository"
                ? scope.projects
                    .map((p) => projects.find((x) => x.projectId === p.projectId)?.name ?? m.unknown)
                    .join(", ")
                : m.unknown}
        </p>
      )}
      <p className="line-clamp-2 text-sm text-muted-foreground">{skill.summary || m.unknown}</p>
      <p>
        {use
          ? conditionSentence(use.conditions, locale, true)
              .split("\u0001")
              .map((part, i) => (i % 2 === 1 ? <code key={i}>{part}</code> : part))
          : m.unknown}
      </p>
      <p className="text-sm text-muted-foreground">
        <code>{skill.id}</code> · {m[skill.source]}
      </p>
      {page.project && <p className="text-sm text-muted-foreground">{why}</p>}
    </article>
  );
}
