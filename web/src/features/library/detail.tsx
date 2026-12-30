"use client";
import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import type { components } from "@/generated/api";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Select, SelectField } from "@/components/ui/select";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useStudio } from "@/lib/studio-provider";
import { useLocale } from "@/lib/i18n/provider";
import { messages, stackName } from "./messages";
import type { Part } from "./content";
import { useParsedEntries } from "./parsed-entries";
import { LibraryActions } from "./actions";

type Detail = components["schemas"]["ReleaseDetail"];
type Props = {
  release: Detail;
  etag: string | null;
  owner: boolean;
  refresh: () => void;
  params: URLSearchParams;
  go: (change: Record<string, string>) => void;
};
type Words = (typeof messages)["en" | "vi"];
const value = (v: string | null, m: Words) => v ?? m.noData;
function Code({ text }: { text: string }) {
  return (
    <pre
      tabIndex={0}
      className="min-w-0 whitespace-pre-wrap break-all rounded-md border border-border bg-muted p-3 text-xs"
    >
      {text}
    </pre>
  );
}
export function Content({ parts, m }: { parts: Part[]; m: Words }) {
  return (
    <div className="space-y-3">
      {parts.map((part, i) => {
        if (part.type === "text")
          return (
            <p key={i} className="whitespace-pre-wrap break-words">
              {part.text}
            </p>
          );
        if (part.type === "heading")
          return (
            <h3 key={i} className="font-semibold">
              {part.text}
            </h3>
          );
        if (part.type === "code") return <Code key={i} text={part.text} />;
        if (part.type === "examples")
          return (
            <div key={i} className="grid min-w-0 gap-4 md:grid-cols-2">
              <section className="min-w-0 rounded-md border border-border p-3">
                <h3 className="font-semibold">{m.wrongExample}</h3>
                <p className="whitespace-pre-wrap break-words">{part.wrong}</p>
              </section>
              <section className="min-w-0 rounded-md border border-border p-3">
                <h3 className="font-semibold">{m.rightExample}</h3>
                <p className="whitespace-pre-wrap break-words">{part.right}</p>
              </section>
            </div>
          );
        if (part.type === "case")
          return (
            <div key={i} className="space-y-3">
              {(["symptom", "cause", "fix", "prevention"] as const).map((k) => (
                <p key={k}>
                  <strong>{m[k]}: </strong>
                  {value(part[k], m)}
                </p>
              ))}
              <div className="grid min-w-0 gap-4 md:grid-cols-2">
                {(["before", "after"] as const).map((k) => (
                  <section key={k} className="min-w-0 space-y-2">
                    <h3 className="font-semibold">{m[k]}</h3>
                    {Object.entries(part[k]).map(([name, code]) => (
                      <div key={name}>
                        <p className="break-all">{name}</p>
                        <Code text={code} />
                      </div>
                    ))}
                  </section>
                ))}
              </div>
            </div>
          );
        if (part.type === "check")
          return (
            <dl key={i} className="space-y-2">
              {[
                [m.tool, part.tool],
                [m.mode, part.mode],
                [m.rules, part.rules.join(", ") || null],
              ].map(([label, v]) => (
                <div key={label}>
                  <dt className="font-semibold">{label}</dt>
                  <dd>{value(v, m)}</dd>
                </div>
              ))}
            </dl>
          );
        return (
          <div key={i} className="space-y-2">
            <p>
              {m.kind}: {value(part.kind, m)}
            </p>
            <p>
              {m.path}: {value(part.path, m)}
            </p>
            <p>
              {m.placeholders}: {part.placeholders.join(", ") || m.noData}
            </p>
            <p>
              {m.version}: {value(part.version, m)}
            </p>
            <p>
              {m.status}: {value(part.state, m)}
            </p>
            <p>
              {m.test}: {value(part.test, m)}
            </p>
            <p>
              {m.rules}: {part.rules.join(", ") || m.noData}
            </p>
            <p>
              {m.versions}:{" "}
              {Object.entries(part.versions)
                .map(([name, version]) => `${name}: ${version}`)
                .join(" · ") || m.noData}
            </p>
            <p>
              {m.usageRights}: {value(part.rights, m)}
            </p>
            {part.code === null ? <p>{m.noData}</p> : <Code text={part.code} />}
          </div>
        );
      })}
    </div>
  );
}
export function LibraryDetail({ release, etag, owner, refresh, params, go }: Props) {
  const { client } = useStudio();
  const parsed = useParsedEntries(release.items);
  const [source, setSource] = useState<components["schemas"]["LibrarySourceView"] | null>(null);
  const [exportError, setExportError] = useState(false);
  async function download() {
    try {
      const result = await client!.libraryExport(release.digest);
      if (result.kind !== "done") throw Error();
      const url = URL.createObjectURL(
        new Blob([JSON.stringify(result.value, null, 2)], { type: "application/json" }),
      );
      const a = document.createElement("a");
      a.href = url;
      a.download = "library.json";
      a.click();
      URL.revokeObjectURL(url);
      setExportError(false);
    } catch {
      setExportError(true);
    }
  }
  const { locale } = useLocale();
  const m = messages[locale];
  const available = ["foundation", ...release.stacks.map((s) => s.id)];
  const linked = release.items.find((i) => i.id === params.get("item"));
  const stack =
    params.get("stack") ??
    (linked && (linked.stack ?? "foundation")) ??
    available.find((s) => release.items.some((i) => (i.stack ?? "foundation") === s)) ??
    "foundation";
  const kind = params.get("kind") ?? "";
  const state = params.get("state") ?? "";
  const items = release.items.filter(
    (i) => (i.stack ?? "foundation") === stack && (!kind || i.kind === kind) && (!state || i.state === state),
  );
  const item = items.find((i) => i.id === params.get("item"));
  const panel = useRef<HTMLElement>(null);
  const itemId = item?.id;
  // Màn hẹp xếp chi tiết dưới danh sách, nên mục vừa chọn phải được cuộn tới.
  useEffect(() => {
    const box = panel.current;
    if (itemId && box && box.getBoundingClientRect().top > window.innerHeight / 2)
      box.scrollIntoView({ block: "start" });
  }, [itemId]);
  return (
    <div className="min-w-0 space-y-4">
      <Button variant="outline" onClick={() => go({ release: "", stack: "", kind: "", state: "", item: "" })}>
        {m.back}
      </Button>
      <div className="flex flex-wrap items-center gap-3">
        <h2 className="min-w-0 font-semibold wrap-anywhere">{release.version}</h2>
        <Badge>{m[release.state as keyof typeof m] ?? release.state}</Badge>
        <Link className="underline" href="/workspace/agents">
          {m.registry}
        </Link>
        {owner && (
          <LibraryActions
            operation="approve"
            showTrigger={release.state === "verified"}
            currentState={messages[locale][release.state as keyof typeof m] ?? release.state}
            digest={release.digest}
            revision={release.revision}
            etag={etag}
            refresh={refresh}
          />
        )}
        <Button size="sm" variant="outline" onClick={() => void download()}>
          {m.exportLibrary}
        </Button>
      </div>
      {exportError && <p role="alert">{m.commandError}</p>}
      {source?.digest && (
        <LibraryActions
          operation="withdraw"
          digest={source.digest}
          source={
            release.items
              .flatMap((item) => item.sources ?? [])
              .find((entry) => entry.digest === source.digest) ?? source
          }
          refresh={refresh}
          trigger={false}
          close={() => setSource(null)}
        />
      )}
      <Tabs value={stack} onValueChange={(s) => go({ stack: s, item: "" })} activationMode="manual">
        <TabsList aria-label={m.stacks} className="flex flex-wrap gap-1 border-b border-border pb-2">
          {available.map((s) => (
            <TabsTrigger key={s} value={s}>
              {s === "foundation" ? m.foundation : stackName(s)}
            </TabsTrigger>
          ))}
        </TabsList>
        {available
          .filter((value) => value !== stack)
          .map((value) => (
            <TabsContent key={value} value={value} />
          ))}
        <TabsContent value={stack} className="mt-4 grid min-w-0 gap-4 lg:grid-cols-2">
          <section className="min-w-0 space-y-3 rounded-xl border border-border bg-card p-4">
            <h2 className="sr-only">{m.releases}</h2>
            <div className="flex flex-wrap gap-3">
              <SelectField label={m.kind} layout="inline" htmlFor="library-kind">
                <Select
                  id="library-kind"
                  value={kind}
                  onChange={(e) => go({ kind: e.target.value, item: "" })}
                >
                  <option value="">{m.all}</option>
                  {(
                    [
                      "rule",
                      "review",
                      "syntax",
                      "structure",
                      "check",
                      "case",
                      "file_template",
                      "test_template",
                    ] as const
                  ).map((k) => (
                    <option key={k} value={k}>
                      {m[k]}
                    </option>
                  ))}
                </Select>
              </SelectField>
              <SelectField label={m.status} layout="inline" htmlFor="library-state">
                <Select
                  id="library-state"
                  value={state}
                  onChange={(e) => go({ state: e.target.value, item: "" })}
                >
                  <option value="">{m.all}</option>
                  {(["usable", "unproven", "revoked_rights", "revoked_outdated"] as const).map((s) => (
                    <option key={s} value={s}>
                      {m[s]}
                    </option>
                  ))}
                </Select>
              </SelectField>
            </div>
            {items.length ? (
              <ul className="space-y-2">
                {items.map((i) => (
                  <li key={i.id}>
                    <Button
                      size="sm"
                      variant="outline"
                      className="h-auto w-full justify-between gap-2 whitespace-normal text-left"
                      aria-pressed={item?.id === i.id}
                      onClick={() => go({ item: i.id })}
                    >
                      <span className="min-w-0 break-words">
                        <strong>
                          {i.state === "revoked_rights" ? i.id : (parsed.get(i.id)?.title ?? i.id)}
                        </strong>
                        <small className="block break-all">{i.id}</small>
                      </span>
                      <span>
                        <Badge>{m[i.kind]}</Badge> <Badge>{m[i.state]}</Badge>
                      </span>
                    </Button>
                  </li>
                ))}
              </ul>
            ) : (
              <p>{m.noResults}</p>
            )}
          </section>
          <section
            ref={panel}
            aria-label={m.details}
            tabIndex={0}
            className="min-w-0 scroll-mt-4 space-y-3 rounded-xl border border-border bg-card p-4 lg:sticky lg:top-4 lg:max-h-[calc(100vh-2rem)] lg:self-start lg:overflow-y-auto"
          >
            <h2 className="font-semibold wrap-anywhere">
              {item && item.state !== "revoked_rights" ? (parsed.get(item.id)?.title ?? item.id) : m.details}
            </h2>
            {item ? (
              <>
                <Badge>{m[item.state]}</Badge>
                {item.state === "revoked_rights" ? (
                  <p>{m.rights}</p>
                ) : (
                  <>
                    {item.content === null ? (
                      <p>{m.noData}</p>
                    ) : (
                      <Content parts={parsed.get(item.id)?.parts ?? []} m={m} />
                    )}
                    <h3 className="font-semibold">{m.source}</h3>
                    {item.sources?.length ? (
                      item.sources.map((s, i) => (
                        <div key={i} className="space-y-3 rounded-md border border-border p-3">
                          <dl className="space-y-2">
                            {(
                              [
                                [m.repository, s.repository],
                                [m.path, s.path],
                                [m.anchor, s.anchor],
                                [m.author, s.author],
                                [m.license, s.license],
                                [m.digest, s.digest],
                                [m.withdrawnSince, s.revokedReason ? m[`revoked_${s.revokedReason}`] : null],
                              ] as const
                            )
                              .filter(([label, v]) => v !== null || label !== m.withdrawnSince)
                              .map(([label, v]) => (
                                <div key={label} className="grid gap-x-3 sm:grid-cols-[8rem_minmax(0,1fr)]">
                                  <dt className="text-muted-foreground">{label}</dt>
                                  <dd className="break-all">{value(v, m)}</dd>
                                </div>
                              ))}
                          </dl>
                          {owner && s.digest && s.revokedReason !== "rights" && (
                            <Button size="sm" variant="destructive" onClick={() => setSource(s)}>
                              {m.withdrawSource}
                            </Button>
                          )}
                        </div>
                      ))
                    ) : (
                      <p>{m.noData}</p>
                    )}
                  </>
                )}
                <p className="break-all">
                  {m.receipt}: {value(item.receiptDigest, m)}
                </p>
              </>
            ) : (
              <p>{m.choose}</p>
            )}
          </section>
        </TabsContent>
      </Tabs>
    </div>
  );
}
