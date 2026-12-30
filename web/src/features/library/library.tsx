"use client";
import { useEffect, useState } from "react";
import Link from "next/link";
import { Input } from "@/components/ui/input";
import { useParsedEntries } from "./parsed-entries";
import { kinds } from "./stack";
import { PageHeader } from "@/components/page-header";
import { Badge } from "@/components/ui/badge";
import { Table, TableRow, TableCell, TableHead } from "@/components/ui/table";
import { formatDateTime } from "@/lib/format";
import { Button } from "@/components/ui/button";
import { useLoad } from "@/features/evaluations/parts";
import { useLocale } from "@/lib/i18n/provider";
import { useStudio } from "@/lib/studio-provider";
import { LibraryActions } from "./actions";
import { LibraryDetail } from "./detail";
import { OutsidePackages } from "./outside-packages";
import { messages, stackName } from "./messages";
import { useDisplayRelease } from "./use-display-release";

export function Library() {
  const { client } = useStudio();
  const { locale } = useLocale();
  const m = messages[locale];
  const [owner, setOwner] = useState(false);
  useEffect(() => {
    let live = true;
    client?.viewerKind().then(
      (kind) => {
        if (live) setOwner(kind === "owner");
      },
      () => {},
    );
    return () => {
      live = false;
    };
  }, [client]);
  const [search, setSearch] = useState("");
  const [query, setQuery] = useState("");
  useEffect(() => {
    const update = () => setSearch(window.location.search);
    update();
    window.addEventListener("popstate", update);
    return () => window.removeEventListener("popstate", update);
  }, []);
  const params = new URLSearchParams(search);
  const digest = params.get("release");
  const cursor = params.get("cursor") ?? undefined;
  let trail: string[] = [];
  try {
    const parsed: unknown = JSON.parse(params.get("trail") ?? "[]");
    if (Array.isArray(parsed) && parsed.every((value) => typeof value === "string")) trail = parsed;
  } catch {
    /* Địa chỉ không hợp lệ bắt đầu từ trang đầu. */
  }
  const go = (change: Record<string, string>) => {
    const next = new URLSearchParams(window.location.search);
    Object.entries(change).forEach(([k, v]) => (v ? next.set(k, v) : next.delete(k)));
    window.history.pushState(null, "", `${window.location.pathname}?${next}`);
    setSearch(window.location.search);
  };
  const list = useLoad(client && !digest ? `list:${cursor ?? ""}` : null, async () => {
    const result = await client!.libraryReleases(cursor);
    if (result.kind === "not_found" || result.kind === "not_allowed") return result;
    if (result.kind !== "done") throw Error("load");
    return result;
  });
  const usage = useLoad(client && !digest ? "library-usage" : null, async () => {
    const result = await client!.libraryUsage();
    if (result.kind !== "done") throw Error("load");
    return result.value;
  });
  const display = useDisplayRelease(!digest);
  const activeDigest = display.digest;
  const parsed = useParsedEntries(display.detail?.items);
  const installed = useLoad(client && !digest ? "installed" : null, async () => client!.libraryInstalled());
  const detail = useLoad(client && digest ? `release:${digest}` : null, async () => {
    const result = await client!.libraryRelease(digest!);
    if (result.kind === "not_found") {
      const access = await client!.libraryReleases();
      if (access.kind === "done") return { kind: "gone" as const };
      if (access.kind === "not_found" || access.kind === "not_allowed") return access;
      throw Error("load");
    }
    if (result.kind === "not_allowed") return result;
    if (result.kind !== "done") throw Error("load");
    return result;
  });
  const reloadDetail = detail.reload;
  useEffect(() => {
    if (!digest) return;
    const refresh = () => reloadDetail();
    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible") refresh();
    }, 30000);
    window.addEventListener("focus", refresh);
    return () => {
      window.clearInterval(timer);
      window.removeEventListener("focus", refresh);
    };
  }, [digest, reloadDetail]);
  const headings = [
    m.version,
    m.status,
    m.stacks,
    m.counts,
    m.revoked_rights,
    m.revoked_outdated,
    m.created,
    m.approvedAt,
  ];
  const data = digest ? detail : list;
  if (display.denied || (data.data && (data.data.kind === "not_found" || data.data.kind === "not_allowed")))
    return (
      <div className="space-y-6">
        <PageHeader title={m.title} />
        <p role="alert">
          {locale === "vi" ? "Bạn không có quyền xem Library." : "You do not have access to Library."}
        </p>
      </div>
    );
  return (
    <div className="min-w-0 space-y-6">
      <PageHeader title={m.title} description={m.intro} />
      <p>
        {m.distinction}{" "}
        <Link className="underline" href="/knowledge">
          {m.knowledge}
        </Link>
        .
      </p>
      {data.error && (
        <div role="alert">
          <p>{data.data ? m.refreshError : m.error}</p>
          <Button variant="outline" onClick={data.reload}>
            {m.retry}
          </Button>
        </div>
      )}
      {!data.data && !data.error ? (
        <p role="status">{m.loading}</p>
      ) : digest && detail.data?.kind === "gone" ? (
        <div role="status">
          <p>{m.gone}</p>
          <Button
            variant="outline"
            onClick={() => go({ release: "", stack: "", kind: "", state: "", item: "" })}
          >
            {m.back}
          </Button>
        </div>
      ) : digest && detail.data?.kind === "done" ? (
        <LibraryDetail
          release={detail.data.value.value}
          etag={detail.data.value.etag}
          owner={owner}
          refresh={detail.reload}
          params={params}
          go={go}
        />
      ) : (
        list.data?.kind === "done" && (
          <>
            <OutsidePackages />
            <label className="block max-w-xl space-y-2">
              <span className="block">{m.searchLibrary}</span>
              <Input
                className="w-full"
                type="search"
                value={query}
                onChange={(event) => setQuery(event.target.value)}
              />
            </label>
            {usage.error && <p role="status">{m.usageError}</p>}
            {display.loading && <p role="status">{m.loading}</p>}
            {display.detail && !display.inUse && (
              <p>
                <span>{m.notInUse}</span>{" "}
                <Link className="underline" href="/workspace/agents">
                  {m.agentRegistry}
                </Link>
                .
              </p>
            )}
            {display.detail &&
              (() => {
                const release = display.detail;
                const normalize = (text: string) =>
                  text
                    .normalize("NFD")
                    .replace(/[\u0300-\u036f]/g, "")
                    .toLowerCase()
                    .replace(/đ/g, "d");
                const matches = query.trim()
                  ? release.items.filter(
                      (item) =>
                        item.state !== "revoked_rights" &&
                        normalize(
                          `${parsed.get(item.id)?.title ?? item.id} ${item.id} ${item.content ?? ""}`,
                        ).includes(normalize(query.trim())),
                    )
                  : [];
                return query.trim() ? (
                  <section className="space-y-3">
                    {release.stacks
                      .filter((stack) =>
                        normalize(`${stack.id} ${stackName(stack.id)}`).includes(normalize(query.trim())),
                      )
                      .map((stack) => (
                        <div
                          key={stack.id}
                          className="rounded-xl border border-border bg-card p-4 wrap-anywhere"
                        >
                          <Link
                            className="underline font-semibold"
                            href={`/library/${encodeURIComponent(stack.id)}`}
                          >
                            {stackName(stack.id)}
                          </Link>
                        </div>
                      ))}
                    <p>
                      {m.results}: {matches.length}
                    </p>
                    {[...new Set(matches.slice(0, 50).map((item) => item.stack ?? "foundation"))].map(
                      (stack) => (
                        <section key={stack}>
                          <h2 className="font-semibold wrap-anywhere">
                            {stack === "foundation" ? m.sharedRules : stackName(stack)}
                          </h2>
                          <ul>
                            {matches
                              .slice(0, 50)
                              .filter((item) => (item.stack ?? "foundation") === stack)
                              .map((item) => (
                                <li key={item.id} className="wrap-anywhere">
                                  <Link
                                    className="underline"
                                    href={`/library/${encodeURIComponent(stack)}?tab=${kinds[item.kind]}#${encodeURIComponent(item.id)}`}
                                  >
                                    {parsed.get(item.id)?.title ?? item.id}
                                  </Link>
                                </li>
                              ))}
                          </ul>
                        </section>
                      ),
                    )}
                  </section>
                ) : (
                  <div className="grid min-w-0 gap-4 sm:grid-cols-2 lg:grid-cols-3">
                    {release.items.some((item) => item.stack === null) && (
                      <article className="min-w-0 rounded-xl border border-border bg-card p-4 wrap-anywhere">
                        <h2 className="font-semibold">
                          <Link className="underline" href="/library/foundation">
                            {m.sharedRules}
                          </Link>
                        </h2>
                        <p>
                          {m.rule}:{" "}
                          {release.items.filter((item) => item.stack === null && item.kind === "rule").length}
                        </p>
                        {(usage.data?.items.find((item) => item.stackId === "foundation")?.projects.length ??
                          0) > 0 &&
                          (() => {
                            const projects = usage.data!.items.find(
                              (item) => item.stackId === "foundation",
                            )!.projects;
                            return (
                              <p>
                                {m.usedBy}:{" "}
                                {projects
                                  .slice(0, 3)
                                  .map((project) => project.name)
                                  .join(", ")}
                                {projects.length > 3 ? ` +${projects.length - 3}` : ""}
                              </p>
                            );
                          })()}
                        {release.items.some(
                          (item) => item.stack === null && item.state.startsWith("revoked_"),
                        ) && <Badge>{m.revoked}</Badge>}
                      </article>
                    )}
                    {release.stacks.map((stack) => {
                      const items = release.items.filter((item) => item.stack === stack.id);
                      const projects =
                        usage.data?.items.find((item) => item.stackId === stack.id)?.projects ?? [];
                      return (
                        <article
                          className="min-w-0 rounded-xl border border-border bg-card p-4 wrap-anywhere"
                          key={stack.id}
                        >
                          <h2 className="font-semibold wrap-anywhere">
                            <Link className="underline" href={`/library/${encodeURIComponent(stack.id)}`}>
                              {stackName(stack.id)}
                            </Link>
                          </h2>
                          <p>
                            {Object.entries(stack.supports)
                              .map(([name, version]) => `${stackName(name)} ${version}`)
                              .join(" · ") || m.noData}
                          </p>
                          <p>
                            {m.rule}: {items.filter((item) => item.kind === "rule").length}
                          </p>
                          {projects.length > 0 && (
                            <p>
                              {m.usedBy}:{" "}
                              {projects
                                .slice(0, 3)
                                .map((project) => project.name)
                                .join(", ")}
                              {projects.length > 3 ? ` +${projects.length - 3}` : ""}
                            </p>
                          )}
                          {items.some((item) => item.state.startsWith("revoked_")) && (
                            <Badge>{m.revoked}</Badge>
                          )}
                        </article>
                      );
                    })}
                  </div>
                );
              })()}
            {display.empty && <p>{m.empty}</p>}
            {display.failed && (
              <div role="alert" className="space-y-2">
                <p>{m.error}</p>
                <Button variant="outline" onClick={display.reload}>
                  {m.retry}
                </Button>
              </div>
            )}
            <details className="space-y-4" open={display.empty || undefined}>
              <summary className="cursor-pointer font-semibold">{m.releases}</summary>
              {installed.data?.kind === "done" && (
                <div className="space-y-3">
                  {!installed.data.value.imported && (
                    <p className="rounded-xl border border-border bg-card p-4">{m.installed}</p>
                  )}
                  {owner && (
                    <LibraryActions
                      operation="import"
                      showTrigger={!installed.data.value.imported}
                      digest={installed.data.value.digest}
                      refresh={() => {
                        list.reload();
                        display.reload();
                        installed.reload();
                      }}
                    />
                  )}
                </div>
              )}
              <section className="space-y-4 rounded-xl border border-border bg-card p-4">
                <h2 className="font-semibold">{m.releases}</h2>
                {list.data.value.items.length === 0 ? (
                  activeDigest ? (
                    <p>{m.empty}</p>
                  ) : null
                ) : (
                  <div role="region" aria-label={m.releases} tabIndex={0} className="min-w-0">
                    <Table stacked className="text-left">
                      <thead>
                        <tr>
                          {headings.map((label) => (
                            <TableHead key={label} className="pb-2 pr-4 align-bottom">
                              {label}
                            </TableHead>
                          ))}
                        </tr>
                      </thead>
                      <tbody>
                        {list.data.value.items.map((r) => {
                          const cells = [
                            <Button
                              key="version"
                              size="sm"
                              variant="outline"
                              className="h-auto max-w-full whitespace-normal break-all"
                              onClick={() =>
                                go({ release: r.digest, stack: "", item: "", kind: "", state: "" })
                              }
                            >
                              {r.version}
                            </Button>,
                            <span key="status">
                              <Badge>{m[r.state as keyof typeof m] ?? r.state}</Badge>{" "}
                              <Badge>{r.active ? m.active : m.inactive}</Badge>
                            </span>,
                            r.stacks.map(stackName).join(" · ") || m.noData,
                            r.counts.map((c) => `${m[c.kind]} ${c.count}`).join(" · "),
                            r.revokedRights,
                            r.revokedOutdated,
                            formatDateTime(
                              r.createdAt,
                              locale,
                              Intl.DateTimeFormat().resolvedOptions().timeZone,
                            ),
                            formatDateTime(
                              r.approvedAt,
                              locale,
                              Intl.DateTimeFormat().resolvedOptions().timeZone,
                            ),
                          ];
                          return (
                            <TableRow key={r.digest}>
                              {cells.map((cell, i) => (
                                <TableCell key={i} label={i ? headings[i] : undefined} className="py-2 pr-4">
                                  {cell}
                                </TableCell>
                              ))}
                            </TableRow>
                          );
                        })}
                      </tbody>
                    </Table>
                  </div>
                )}
                {cursor && (
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={() => {
                      const previous = trail.at(-1) ?? "";
                      const remaining = trail.slice(0, -1);
                      go({
                        cursor: previous,
                        trail: remaining.length ? JSON.stringify(remaining) : "",
                        page: previous ? String(Math.max(1, Number(params.get("page") ?? "1") - 1)) : "",
                      });
                    }}
                  >
                    {m.previous}
                  </Button>
                )}{" "}
                <span>
                  {m.page}: {Number(params.get("page") ?? "1")}
                </span>{" "}
                {list.data.value.nextCursor && (
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={() =>
                      go({
                        cursor: list.data?.kind === "done" ? (list.data.value.nextCursor ?? "") : "",
                        page: String(Number(params.get("page") ?? "1") + 1),
                        trail: JSON.stringify([...trail, cursor ?? ""]),
                      })
                    }
                  >
                    {m.next}
                  </Button>
                )}
              </section>
            </details>
          </>
        )
      )}
    </div>
  );
}
