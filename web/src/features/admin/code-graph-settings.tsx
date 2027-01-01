"use client";
import { useEffect, useState } from "react";
import { WritableScope, useWritable } from "@/components/async-state";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";
import { CodeGraph } from "@/features/repositories/code-graph";
import { isApiError } from "@/lib/api/errors";
import { useLocale, useT } from "@/lib/i18n/provider";
import { useStudio } from "@/lib/studio-provider";
import type { RepositoryView, SettingsView } from "@/lib/studio-client";

type Row = { name: string; view: RepositoryView };
export function CodeGraphSettings({
  data,
  busy,
  onToggle,
  onEdit,
}: {
  data: SettingsView;
  busy: boolean;
  onToggle: () => void;
  onEdit: () => void;
}) {
  const { client, projects, snapshot, status, projectId } = useStudio();
  const writable = useWritable();
  const t = useT();
  const { locale } = useLocale();
  const [rows, setRows] = useState<Row[] | null>(null);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let live = true;
    if (!client) return;
    void Promise.all(
      projects.map(async (project) => {
        const items: Row[] = [];
        let cursor: string | undefined;
        do {
          const page = await client.listRepositories(project.projectId, cursor);
          for (let offset = 0; offset < page.items.length; offset += 8) {
            const views = await Promise.all(
              page.items
                .slice(offset, offset + 8)
                .map((item) => client.getRepositoryView(project.projectId, item.repository_id)),
            );
            items.push(
              ...views.map((view) => ({
                name: `${project.name} / ${
                  view.data.url
                    .split("/")
                    .pop()
                    ?.replace(/\.git$/, "") ?? view.data.url
                }`,
                view,
              })),
            );
          }
          cursor = page.nextCursor;
        } while (cursor);
        return items;
      }),
    ).then(
      (values) => {
        if (live) {
          setRows(values.flat());
          setFailed(false);
        }
      },
      (error: unknown) => {
        if (live) {
          if (isApiError(error, "project_unavailable") || isApiError(error, "owner_only")) setRows(null);
          setFailed(true);
        }
      },
    );
    return () => {
      live = false;
    };
  }, [client, projects, snapshot?.streamSeq, attempt]);
  useEffect(() => {
    if (!client) return;
    let live = true;
    const subscriptions: (() => void)[] = [];
    for (const project of projects) {
      if (project.projectId === projectId) continue;
      void client.snapshot(project.projectId).then(
        (value) => {
          if (!live) return;
          subscriptions.push(
            client.subscribe(
              project.projectId,
              value.streamSeq,
              () => {
                if (live) setAttempt((n) => n + 1);
              },
              () => {
                if (live) setAttempt((n) => n + 1);
              },
            ),
          );
        },
        () => {
          if (live) setFailed(true);
        },
      );
    }
    return () => {
      live = false;
      subscriptions.forEach((unsubscribe) => unsubscribe());
    };
  }, [client, projects, projectId]);
  useEffect(() => {
    if (!rows?.some(({ view }) => ["queued", "building"].includes(view.codeMap.state))) return;
    const timer = window.setInterval(() => setAttempt((n) => n + 1), 5000);
    return () => window.clearInterval(timer);
  }, [rows]);
  const details = data.settingDetails;
  return (
    <section className="min-w-0 rounded-xl border border-border bg-card p-4 sm:p-5">
      <h2 className="text-lg font-semibold">{t("repositories.map.title")}</h2>
      <p className="mb-3 text-sm text-muted-foreground">{t("repositories.map.settingsDescription")}</p>
      {failed && (
        <div role="alert" className="text-sm">
          {t("repositories.map.loadError")}{" "}
          <Button variant="link" onClick={() => setAttempt((n) => n + 1)}>
            {t("retry")}
          </Button>
        </div>
      )}
      {!rows && !failed && <p role="status">{t("loading")}</p>}
      {rows?.length === 0 && !failed && <p className="text-sm">{t("noData")}</p>}
      <WritableScope writable={writable && (status === "ready" || status === "empty") && !failed}>
        {rows?.map(({ name, view }) => (
          <CodeGraph
            key={`${view.data.project_id}/${view.data.repository_id}`}
            repository={view}
            name={name}
            onChange={() => setAttempt((n) => n + 1)}
          />
        ))}
      </WritableScope>
      {details?.code_map_prompt && (
        <div className="flex items-center justify-between gap-4 border-t border-border py-3 text-sm">
          <span>{t("repositories.map.prompt")}</span>
          <Switch
            aria-label={t("repositories.map.prompt")}
            checked={details.code_map_prompt.value === "on"}
            disabled={!writable || busy || !details.code_map_prompt.changeable}
            onClick={onToggle}
          />
        </div>
      )}
      {details?.code_map_prompt_tokens && (
        <div className="flex items-center justify-between gap-4 border-t border-border py-3 text-sm">
          <div>
            <span className="font-semibold">{t("repositories.map.tokenLimit")}</span>:{" "}
            {typeof details.code_map_prompt_tokens.value === "number"
              ? new Intl.NumberFormat(locale).format(details.code_map_prompt_tokens.value)
              : t("noData")}
            <span className="block text-muted-foreground">{t("repositories.map.tokenHelp")}</span>
          </div>
          <Button
            variant="outline"
            aria-label={locale === "vi" ? "Sửa giới hạn token bản đồ" : "Edit code graph token limit"}
            disabled={!writable || busy || !details.code_map_prompt_tokens.changeable}
            onClick={onEdit}
          >
            {locale === "vi" ? "Sửa" : "Edit"}
          </Button>
        </div>
      )}
    </section>
  );
}
