"use client";
import { useEffect, useState } from "react";
import { PageHeader } from "@/components/page-header";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useStudio } from "@/lib/studio-provider";
import { CasesTab } from "./cases-tab";
import { OfficeTab } from "./office-tab";
import { Pending, useLoad, useMessages, Warning } from "./parts";
import { ReleaseTab } from "./release-tab";
import { VersionsTab } from "./versions-tab";

const tabs = ["release", "cases", "versions", "office"] as const;
export type Go = (values: Record<string, string>, replace?: boolean) => void;

/** Địa chỉ giữ chỗ đang xem, nên tải lại trang vẫn ở đúng tab, ca và bộ lọc. */
function useAddress(): [URLSearchParams, Go] {
  const [search, setSearch] = useState<string | null>(null);
  useEffect(() => {
    const update = () => setSearch(window.location.search);
    update();
    window.addEventListener("popstate", update);
    return () => window.removeEventListener("popstate", update);
  }, []);
  const go: Go = (values, replace = false) => {
    const query = new URLSearchParams(Object.entries(values).filter(([, value]) => value)).toString();
    const url = `${window.location.pathname}${query ? `?${query}` : ""}`;
    window.history[replace ? "replaceState" : "pushState"](null, "", url);
    setSearch(window.location.search);
  };
  return [new URLSearchParams(search ?? ""), go];
}

export function Evaluations() {
  const { client } = useStudio();
  const { m } = useMessages();
  const [params, go] = useAddress();
  const tab = tabs.find((name) => name === params.get("tab")) ?? "release";
  const version = useLoad(client ? "version" : null, () => client!.evaluationVersion());
  const data = version.data;
  const mismatch = data?.active && data.active.version !== data.installed?.version;
  return (
    <div className="min-w-0 space-y-6">
      <PageHeader title={m.title} description={m.description} />
      {mismatch ? <Warning>{m.mismatch}</Warning> : null}
      <Tabs value={tab} onValueChange={(value) => go({ tab: value })} activationMode="manual">
        <TabsList aria-label={m.tabs} className="flex flex-wrap gap-1 border-b border-border pb-2">
          {tabs.map((name) => (
            <TabsTrigger key={name} value={name}>
              {m[name]}
            </TabsTrigger>
          ))}
        </TabsList>
        <TabsContent value="release" className="mt-4">
          <ReleaseTab />
        </TabsContent>
        <TabsContent value="cases" className="mt-4">
          <CasesTab params={params} go={go} />
        </TabsContent>
        <TabsContent value="versions" className="mt-4">
          {data ? (
            <VersionsTab data={data} stale={version.error !== null} />
          ) : (
            <Pending error={version.error} reload={version.reload} />
          )}
        </TabsContent>
        <TabsContent value="office" className="mt-4">
          <OfficeTab />
        </TabsContent>
      </Tabs>
    </div>
  );
}
