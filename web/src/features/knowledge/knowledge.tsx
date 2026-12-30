"use client";
import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { PageHeader } from "@/components/page-header";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select, SelectField } from "@/components/ui/select";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useCommandIntent, useStudio } from "@/lib/studio-provider";
import type { KnowledgeAction, KnowledgeResult } from "@/lib/studio-client";
import { useProjectLink } from "@/lib/use-project-link";
import { Activity } from "./activity";
import type { Send } from "./command-dialog";
import { useLoad, useMessages, type Go } from "./parts";
import { Proposals } from "./proposals";
import { SourceDetail } from "./source-detail";
import { SourceList } from "./source-list";
import { VersionDetail } from "./version-detail";

const tabs = ["waiting", "project", "shared", "proposals"] as const;
const statuses = ["draft", "pending", "approved", "published", "revoked"] as const;
const kinds = ["corpus", "lesson", "promoted"] as const;

/** Địa chỉ giữ tab, bộ lọc và chỗ đang xem, nên tải lại trang vẫn như cũ. */
function useAddress(): [URLSearchParams, Go] {
  const [search, setSearch] = useState("");
  useEffect(() => {
    const update = () => setSearch(window.location.search);
    update();
    window.addEventListener("popstate", update);
    return () => window.removeEventListener("popstate", update);
  }, []);
  const go: Go = (values) => {
    const query = new URLSearchParams(Object.entries(values).filter(([, value]) => value)).toString();
    window.history.pushState(null, "", `${window.location.pathname}${query ? `?${query}` : ""}`);
    setSearch(window.location.search);
  };
  return [new URLSearchParams(search), go];
}

export function Knowledge() {
  const { client, projectId } = useStudio();
  const { m, fill, locale } = useMessages();
  const [params, move] = useAddress();
  // Bản vừa lưu: màn hình của nó được dựng lại nên lời báo phải nằm ở đây, đến lần chuyển trang sau.
  const [saved, setSaved] = useState<string | null>(null);
  const go: Go = (values) => {
    setSaved(null);
    move(values);
  };
  useProjectLink();
  const [owner, setOwner] = useState(false);
  const [round, setRound] = useState(0);
  useEffect(() => {
    let live = true;
    // Chưa đọc được vai trò thì không hiện lệnh.
    client?.viewerKind().then(
      (kind) => live && setOwner(kind === "owner"),
      () => undefined,
    );
    return () => {
      live = false;
    };
  }, [client]);
  const ready = client && projectId;
  const waiting = useLoad(ready ? `waiting:${projectId}` : null, () =>
    Promise.all(
      [projectId, null].map((scope) => client!.knowledgeSources(scope, { waiting: true, limit: 200 })),
    ),
  );
  const send = useCallback(
    // `Omit` gộp các nhánh của union; `Send` ở dưới giữ đúng từng nhánh.
    (input: object): Promise<KnowledgeResult> => client!.knowledgeCommand(input as KnowledgeAction),
    [client],
  );
  const command = useCommandIntent<KnowledgeAction, never, KnowledgeResult>(send) as Send;
  const changed = () => {
    setRound((n) => n + 1);
    waiting.reload();
  };

  const tab = tabs.find((name) => name === params.get("tab")) ?? "waiting";
  const query = {
    status: params.get("status") ?? "",
    kind: params.get("kind") ?? "",
    stack: params.get("stack") ?? "",
  };
  const sourceId = params.get("source");
  const versionId = params.get("version");
  const scope = params.get("scope") === "shared" ? null : projectId;
  const count = waiting.data
    ? `${waiting.data.reduce((sum, list) => sum + list.items.length, 0)}${waiting.data.some((list) => list.nextCursor) ? "+" : ""}`
    : "";
  const retrievalOff = waiting.data?.[0]?.retrieval === "off";
  const filter = (name: string, value: string) => go({ tab, ...query, [name]: value });
  const list = (title: string, listScope: string | null, isWaiting: boolean) => (
    <SourceList
      title={title}
      scope={listScope}
      query={{ ...query, ...(isWaiting && { waiting: true }) }}
      round={round}
      empty={isWaiting ? m.emptyWaiting : m.empty}
      go={go}
    />
  );
  const filters = (
    <form
      aria-label={m.filters}
      className="flex flex-wrap items-end gap-3"
      onSubmit={(event) => {
        event.preventDefault();
        filter("stack", String(new FormData(event.currentTarget).get("stack") ?? "").trim());
      }}
    >
      <SelectField label={m.status} layout="inline">
        <Select value={query.status} onChange={(event) => filter("status", event.target.value)}>
          <option value="">{m.all}</option>
          {statuses
            .filter((value) => tab !== "waiting" || value === "pending" || value === "approved")
            .map((value) => (
              <option key={value} value={value}>
                {m[value]}
              </option>
            ))}
        </Select>
      </SelectField>
      <SelectField label={m.kind} layout="inline">
        <Select value={query.kind} onChange={(event) => filter("kind", event.target.value)}>
          <option value="">{m.all}</option>
          {kinds.map((value) => (
            <option key={value} value={value}>
              {m[value]}
            </option>
          ))}
        </Select>
      </SelectField>
      <label className="inline-flex max-w-full items-center gap-2">
        {m.stack}
        <Input
          key={query.stack}
          name="stack"
          className="min-w-0"
          defaultValue={query.stack}
          maxLength={100}
        />
      </label>
      <Button type="submit" variant="outline">
        {m.apply}
      </Button>
    </form>
  );

  return (
    <div className="min-w-0 space-y-6">
      <PageHeader title={m.title} description={m.description} />
      <p>
        {locale === "vi"
          ? "Quy ước và bài học riêng của dự án nằm ở đây; cách dùng công nghệ nằm ở"
          : "Project conventions and lessons are here; guidance on using technology is in"}{" "}
        <Link className="underline" href="/library">
          {locale === "vi" ? "Thư viện" : "Library"}
        </Link>
        .
      </p>
      {retrievalOff && <p className="rounded-xl border border-border bg-card p-4">{m.retrievalOff}</p>}
      {!ready ? (
        <p role="status">{m.loading}</p>
      ) : sourceId && versionId ? (
        <VersionDetail
          key={versionId}
          scope={scope}
          sourceId={sourceId}
          versionId={versionId}
          owner={owner}
          command={command}
          changed={changed}
          go={go}
          recorded={saved === versionId}
          onSaved={(created) => {
            go({ source: sourceId, version: created, scope: scope === null ? "shared" : "project" });
            setSaved(created);
          }}
        />
      ) : sourceId ? (
        <SourceDetail
          key={sourceId}
          scope={scope}
          sourceId={sourceId}
          owner={owner}
          command={command}
          changed={changed}
          go={go}
        />
      ) : (
        <Tabs value={tab} onValueChange={(value) => go({ tab: value })} activationMode="manual">
          <TabsList aria-label={m.tabs} className="flex flex-wrap gap-1 border-b border-border pb-2">
            {tabs.map((name) => (
              <TabsTrigger key={name} value={name}>
                {name === "waiting" && count ? fill(`${m.waiting} ({count})`, { count }) : m[name]}
              </TabsTrigger>
            ))}
          </TabsList>
          <TabsContent value="waiting" className="mt-4 space-y-4">
            {filters}
            {list(m.project, projectId, true)}
            {list(m.shared, null, true)}
          </TabsContent>
          <TabsContent value="project" className="mt-4 space-y-4">
            {filters}
            {list(m.project, projectId, false)}
            <Activity />
          </TabsContent>
          <TabsContent value="shared" className="mt-4 space-y-4">
            {filters}
            {list(m.shared, null, false)}
          </TabsContent>
          <TabsContent value="proposals" className="mt-4">
            <Proposals projectId={projectId} />
          </TabsContent>
        </Tabs>
      )}
    </div>
  );
}
