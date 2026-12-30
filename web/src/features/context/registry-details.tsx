import { useEffect, useState } from "react";
import { useStudio } from "@/lib/studio-provider";
import { RegistrySuggestionsPanel } from "./registry-suggestions-panel";
import { RegistryHistoryPanel } from "./registry-history-panel";
import Link from "next/link";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import type { AgentRegistry } from "@/lib/agent-management";
import { stageLabel } from "@/lib/registry";
import { RegistryEditor } from "./registry-editor";
import { roleNames } from "./messages";
import { fixedDescriptions, registryMessages } from "./registry-messages";
type Stage = AgentRegistry["stages"][number];
export function RegistryDetails({
  stage: s,
  locale,
  stages,
  onSelectStage,
  onDirtyChange,
  onApproved,
  pointerRevision,
  tab = "settings",
  onTabChange = () => {},
}: {
  tab?: "settings" | "suggestions" | "history";
  onTabChange?: (tab: "settings" | "suggestions" | "history") => void;
  stage: Stage;
  locale: "en" | "vi";
  stages?: Stage[];
  onSelectStage?: (id: string) => void;
  onDirtyChange?: (dirty: boolean) => void;
  onApproved?: () => Promise<Stage | void>;
  pointerRevision?: number;
}) {
  const { client } = useStudio();
  const [open, setOpen] = useState<number | null>(null);
  const [hasDraft, setHasDraft] = useState(false);
  const showSuggestions = s.kind === "llm" && tab === "suggestions";
  useEffect(() => {
    if (!client || !showSuggestions) return;
    let live = true;
    void (async () => {
      let cursor: string | undefined;
      let found = false;
      do {
        const page = await client.agentDrafts(cursor);
        found ||= page.items.some(
          (draft) => draft.stageId === s.id && (draft.state === "open" || draft.state === "checked"),
        );
        cursor = page.nextCursor ?? undefined;
      } while (cursor && !found);
      if (live) setHasDraft(found);
      // Không đọc được thì để server từ chối bằng `draft_exists`.
    })().catch(() => {});
    return () => {
      live = false;
    };
  }, [client, showSuggestions, s.id]);
  const m = registryMessages[locale],
    r = s.readOnly,
    settings = s.settings;
  const outputs =
    r.outputs
      .map((o) => String(o.name ?? ""))
      .filter(Boolean)
      .join(", ") || m.noData;
  const facts = (rows: [string, React.ReactNode][]) => (
    <dl className="divide-y divide-border">
      {rows.map(([name, value]) => (
        <div key={name} className="grid gap-1 py-2 sm:grid-cols-3">
          <dt className="text-muted-foreground">{name}</dt>
          <dd className="break-words sm:col-span-2">{value}</dd>
        </div>
      ))}
    </dl>
  );
  const inputs = (
    <>
      {r.requiredInputs.join(", ") || m.noData}
      {r.optionalInputs.length > 0 && (
        <small className="block">
          {m.optional}: {r.optionalInputs.join(", ")}
        </small>
      )}
    </>
  );
  const title = stageLabel(s.id, locale);
  if (!settings || s.kind !== "llm")
    return (
      <div className="space-y-4">
        <div>
          <h2 className="text-xl font-semibold">{title}</h2>
          <p className="text-sm text-muted-foreground">
            {s.kind === "gate" ? m.gateSubtitle : m.codeSubtitle}
          </p>
        </div>
        <Card className="space-y-4 p-5">
          <Badge>{m.view}</Badge>
          <p>{fixedDescriptions[s.id]?.[locale === "vi" ? 1 : 0] ?? m.unknown}</p>
          {facts([
            [m.receives, inputs],
            [m.hands, outputs],
          ])}
          <p className="text-sm text-muted-foreground">{m.release}</p>
          {s.kind === "gate" && (
            <Link className="text-primary underline" href="/approvals">
              {m.open}
            </Link>
          )}
        </Card>
      </div>
    );
  const write =
    r.write === "isolated_copy"
      ? m.copy
      : r.write === "output_only" || r.write === "none"
        ? m.output
        : r.write;
  const knownTools = r.tools.every((tool) => ["read_file", "write_file", "run_command"].includes(tool));
  const tools =
    knownTools && r.tools.includes("read_file")
      ? r.tools.includes("write_file")
        ? m.editTools
        : m.readTools
      : r.tools.join(", ") || m.noData;
  // Sandbox chặn mạng; stage dùng model vẫn tới được nhà cung cấp model qua proxy.
  const network = r.network === "none" ? m.provider : r.network === "provider_only" ? m.provider : r.network;
  return (
    <div className="space-y-4">
      <div>
        <h2 className="text-xl font-semibold">{title}</h2>
        <p className="text-sm text-muted-foreground">
          {roleNames[s.role]?.[locale === "vi" ? 1 : 0] ?? s.role} ·{" "}
          {locale === "vi"
            ? `Đang dùng bản ${s.versionNumber ?? m.noData}`
            : `Version ${s.versionNumber ?? m.noData} in use`}
        </p>
      </div>
      {s.kind === "llm" && (
        <nav
          className="flex flex-wrap gap-1 border-b border-border pb-2"
          aria-label={locale === "vi" ? "Mục Registry" : "Registry sections"}
        >
          {(["settings", "suggestions", "history"] as const).map((item) => (
            <Button
              key={item}
              variant="ghost"
              className="aria-pressed:bg-selected aria-pressed:text-selected-foreground"
              aria-pressed={tab === item}
              onClick={() => onTabChange(item)}
            >
              {locale === "vi"
                ? { settings: "Cài đặt", suggestions: "Đề xuất", history: "Lịch sử" }[item]
                : { settings: "Settings", suggestions: "Suggestions", history: "History" }[item]}
              {item === "suggestions" && open !== null && ` (${open})`}
            </Button>
          ))}
        </nav>
      )}
      {s.kind === "llm" && (
        // Luôn đọc để nút có số; đọc lại khi mở mục hoặc khi phiên bản đang dùng đổi.
        <div hidden={!showSuggestions}>
          <RegistrySuggestionsPanel
            key={`${s.id}:${pointerRevision}:${showSuggestions}`}
            stageId={s.id}
            locale={locale}
            hasDraft={hasDraft}
            onDraftCreated={() => onTabChange("settings")}
            onCount={setOpen}
          />
        </div>
      )}
      {s.kind === "llm" && tab === "history" && (
        <RegistryHistoryPanel locale={locale} onChanged={() => onApproved?.()} />
      )}
      {(tab === "settings" || s.kind !== "llm") && (
        <RegistryEditor
          key={s.id}
          stage={s}
          stages={stages ?? [s]}
          locale={locale}
          onSelectStage={onSelectStage ?? (() => {})}
          onDirtyChange={onDirtyChange}
          onApproved={onApproved}
          pointerRevision={pointerRevision}
        >
          <Card className="space-y-3 p-5">
            <div className="flex justify-between">
              <h3 className="font-semibold">{m.safety}</h3>
              <Badge>{m.view}</Badge>
            </div>
            <p className="text-muted-foreground">{m.safetyDescription}</p>
            {facts([
              [m.file, write],
              [m.network, network],
              ["Sandbox", r.sandbox ? m.on : m.off],
              [m.tools, tools],
              [m.receives, inputs],
              [m.outputs, outputs],
              [m.rules, m.rulesValue],
              [m.approval, m.approvalValue],
            ])}
          </Card>
        </RegistryEditor>
      )}
    </div>
  );
}
