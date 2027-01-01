"use client";
import { AgentVersionNotice } from "@/components/agent-version-notice";
import { useCallback, useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { PageHeader } from "@/components/page-header";
import { useStudio } from "@/lib/studio-provider";
import { useLocale } from "@/lib/i18n/provider";
import { setLeaveGuard } from "@/lib/leave-guard";
import type { AgentRegistry } from "@/lib/agent-management";
import { screenText } from "./messages";
import { registryMessages } from "./registry-messages";
import { RegistryStages } from "./registry-stages";
import { RegistryDetails } from "./registry-details";
export function Agents() {
  const { client } = useStudio();
  const { locale } = useLocale();
  const m = registryMessages[locale];
  const [data, setData] = useState<AgentRegistry | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [retry, setRetry] = useState(0);
  const [selected, setSelected] = useState("");
  const [tab, setTab] = useState<"settings" | "suggestions" | "history">("settings");
  const [dirty, setDirty] = useState(false);
  const [pending, setPending] = useState<(() => void) | null>(null);
  const dirtyRef = useRef(false);
  const entry = useRef<{ url: string; state: unknown }>({ url: "", state: null });
  const bypass = useRef(false);
  const onDirtyChange = useCallback((value: boolean) => {
    dirtyRef.current = value;
    if (value) entry.current = { url: window.location.href, state: window.history.state };
    setDirty(value);
  }, []);
  useEffect(() => {
    const read = (event?: PopStateEvent) => {
      if (bypass.current) {
        bypass.current = false;
      } else if (dirtyRef.current) {
        // Router của Next cũng nghe popstate: chặn nó, rồi trả lại đúng state của trang này.
        event?.stopImmediatePropagation();
        window.history.pushState(entry.current.state, "", entry.current.url);
        setPending(() => () => {
          bypass.current = true;
          window.history.back();
        });
        return;
      }
      const params = new URLSearchParams(window.location.search);
      setSelected(params.get("stage") ?? "");
      const next = params.get("tab");
      setTab(next === "history" || next === "suggestions" ? next : "settings");
    };
    const click = (event: MouseEvent) => {
      if (
        !dirtyRef.current ||
        bypass.current ||
        event.defaultPrevented ||
        event.button !== 0 ||
        event.metaKey ||
        event.ctrlKey ||
        event.shiftKey ||
        event.altKey
      )
        return;
      const link = (event.target as Element).closest("a[href]") as HTMLAnchorElement | null;
      if (
        !link ||
        link.target ||
        link.origin !== window.location.origin ||
        link.href === window.location.href
      )
        return;
      event.preventDefault();
      event.stopPropagation();
      setPending(() => () => {
        bypass.current = true;
        link.click();
        bypass.current = false;
      });
    };
    read();
    const release = setLeaveGuard(read);
    document.addEventListener("click", click, true);
    return () => {
      release();
      document.removeEventListener("click", click, true);
    };
  }, []);
  useEffect(() => {
    if (!client) return;
    let live = true;
    void client.agentRegistry().then(
      (result) => {
        if (live) setData(result.value);
      },
      (err: unknown) => {
        if (live) setError(err instanceof Error ? err.message : "error");
      },
    );
    return () => {
      live = false;
    };
  }, [client, retry]);
  const chosen =
    data?.stages.find((s) => s.id === selected) ??
    data?.stages.find((s) => s.kind === "llm") ??
    data?.stages[0];
  function chooseNow(id: string) {
    const url = new URL(window.location.href);
    url.searchParams.set("stage", id);
    url.searchParams.delete("tab");
    setTab("settings");
    window.history.pushState(null, "", url);
    setSelected(id);
  }
  function choose(id: string) {
    if (dirty && id !== chosen?.id) setPending(() => () => chooseNow(id));
    else chooseNow(id);
  }
  function chooseTab(next: typeof tab) {
    const change = () => {
      const url = new URL(window.location.href);
      url.searchParams.set("stage", chosen!.id);
      url.searchParams.set("tab", next);
      window.history.pushState(null, "", url);
      setTab(next);
    };
    if (dirty && tab === "settings" && next !== tab) setPending(() => change);
    else change();
  }
  return (
    <div className="min-w-0 space-y-6">
      <Dialog
        open={pending !== null}
        onOpenChange={(open) => {
          if (!open) setPending(null);
        }}
      >
        <DialogContent>
          <DialogTitle>{locale === "vi" ? "Bỏ thay đổi chưa lưu?" : "Leave unsaved changes?"}</DialogTitle>
          <DialogDescription>
            {locale === "vi" ? "Thay đổi chưa lưu sẽ bị mất." : "Your unsaved changes will be lost."}
          </DialogDescription>
          <Button
            onClick={() => {
              dirtyRef.current = false;
              setDirty(false);
              pending?.();
              setPending(null);
            }}
          >
            {locale === "vi" ? "Rời đi" : "Leave"}
          </Button>
          <Button variant="outline" onClick={() => setPending(null)}>
            {locale === "vi" ? "Hủy" : "Cancel"}
          </Button>
        </DialogContent>
      </Dialog>
      <PageHeader title="Agent Registry" description={m.description} />
      <AgentVersionNotice state={data?.agentVersionState} />
      {error ? (
        <div role="alert" className="space-y-2">
          <p>{error === "context_config_unavailable" ? screenText[locale].error : m.error}</p>
          {error.includes("snapshot") && (
            <p>
              {error}: {m.wait}
            </p>
          )}
          <Button
            variant="link"
            type="button"
            className="underline"
            onClick={() => {
              setError(null);
              setData(null);
              setRetry((n) => n + 1);
            }}
          >
            {m.retry}
          </Button>
        </div>
      ) : !data ? (
        <p role="status">{m.loading}</p>
      ) : (
        chosen && (
          <div className="grid min-w-0 gap-6 lg:grid-cols-[16rem_minmax(0,1fr)]">
            <RegistryStages stages={data.stages} selected={chosen.id} choose={choose} locale={locale} />
            <div className="min-w-0 space-y-4">
              {data.baseChanged && (
                <p role="alert" className="rounded border border-warning bg-warning-surface p-4">
                  {m.base}
                </p>
              )}
              {chosen.contentMissing && <p role="alert">{m.missing}</p>}
              <RegistryDetails
                stage={chosen}
                tab={tab}
                onTabChange={chooseTab}
                locale={locale}
                stages={data.stages}
                onSelectStage={choose}
                onDirtyChange={onDirtyChange}
                pointerRevision={data.pointerRevision}
                onApproved={async () => {
                  if (!client) return;
                  const result = await client.agentRegistry();
                  setData(result.value);
                  return result.value.stages.find((stage) => stage.id === chosen.id);
                }}
              />
            </div>
          </div>
        )
      )}
    </div>
  );
}
