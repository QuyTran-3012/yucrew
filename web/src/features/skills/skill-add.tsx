"use client";
import { useEffect, useRef, useState } from "react";
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import { useLocale } from "@/lib/i18n/provider";
import { useStudio } from "@/lib/studio-provider";
import type { SkillSearch } from "@/lib/skill-add";
import { SkillTicket } from "./skill-ticket";
import { words } from "./skill-add-messages";
export function SkillAdd({
  stages,
  projects,
  onAdded,
}: {
  stages: { id: string }[];
  projects: { projectId: string; name: string }[];
  onAdded?: () => void;
}) {
  const { client } = useStudio();
  const { locale } = useLocale();
  const m = words[locale];
  const communitySource = { hackernews: "Hacker News", github: "GitHub", reddit: "Reddit" } as const;
  const [available, setAvailable] = useState(false);
  const [mode, setMode] = useState<"link" | "need">("link");
  const [link, setLink] = useState("");
  const [need, setNeed] = useState("");
  const [search, setSearch] = useState<SkillSearch | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const keys = useRef<Record<string, string>>({});
  const running = useRef(false);
  const key = (intent: string) => (keys.current[intent] ??= crypto.randomUUID());
  useEffect(() => {
    let alive = true;
    if (!client) return;
    client
      .skillSearches()
      .then((r) => {
        if (!alive || r.kind !== "done") return;
        setAvailable(true);
        const last = r.items[0];
        if (last) {
          setSearch(last);
          if (last.input.kind === "link") {
            setMode("link");
            setLink(last.input.url);
          } else {
            setMode("need");
            setNeed(last.input.text);
          }
        }
      })
      .catch(() => {});
    return () => {
      alive = false;
    };
  }, [client]);
  useEffect(() => {
    if (
      !client ||
      !search ||
      (!["queued", "fetching", "reading"].includes(search.state) && search.community?.state !== "running")
    )
      return;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      if (document.visibilityState === "visible" && !running.current) {
        running.current = true;
        try {
          const next = await client.skillSearch(search.id);
          if (!stopped) {
            setSearch(next);
            setError(null);
          }
        } catch {
          if (!stopped) setError("response_lost");
        } finally {
          running.current = false;
        }
      }
      if (!stopped) timer = setTimeout(poll, 2000);
    };
    timer = setTimeout(poll, 2000);
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
  }, [client, search]);
  if (!client || !available) return null;
  const run = async (action: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    try {
      await action();
    } catch (e) {
      const code = e instanceof Error ? e.message : "response_lost";
      setError(code);
      if (code === "stale_revision" && search) {
        try {
          setSearch(await client.skillSearch(search.id));
        } catch {
          /* Giữ dữ liệu đã nhập. */
        }
      }
    } finally {
      setBusy(false);
    }
  };
  const create = () =>
    run(async () => {
      const input =
        mode === "link" ? { kind: "link" as const, url: link } : { kind: "need" as const, text: need };
      const result = await client.createSkillSearch(input, key(`create:${JSON.stringify(input)}`));
      delete keys.current[`create:${JSON.stringify(input)}`];
      setSearch(await client.skillSearch(result.searchId));
    });
  const active = search && ["queued", "fetching", "reading"].includes(search.state);
  const message = (code: string) => m.codes[code as keyof typeof m.codes] ?? m.error;
  return (
    <section className="min-w-0 space-y-4 rounded-xl border border-border bg-card p-4 wrap-anywhere">
      <h2 className="font-semibold">{m.title}</h2>
      <p className="text-muted-foreground">{m.intro}</p>
      <div className="flex flex-wrap gap-2">
        <Button
          variant={mode === "link" ? "default" : "outline"}
          aria-pressed={mode === "link"}
          onClick={() => setMode("link")}
        >
          {m.link}
        </Button>
        <Button
          variant={mode === "need" ? "default" : "outline"}
          aria-pressed={mode === "need"}
          onClick={() => setMode("need")}
        >
          {m.need}
        </Button>
      </div>
      <form
        className="flex flex-wrap items-end gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          void create();
        }}
      >
        <label className="min-w-0 flex-1 space-y-1">
          <span className="block">{mode === "link" ? m.linkLabel : m.needLabel}</span>
          <Input
            className="w-full min-w-0"
            value={mode === "link" ? link : need}
            onChange={(e) => {
              if (mode === "link") setLink(e.target.value);
              else setNeed(e.target.value);
              keys.current = {};
            }}
          />
        </label>
        <Button type="submit" disabled={busy || !(mode === "link" ? link : need).trim()}>
          {mode === "link" ? m.read : m.find}
        </Button>
      </form>
      {error && <p role="alert">{message(error)}</p>}
      {search && (
        <div className="space-y-3">
          <p role="status">{m[search.state]}</p>
          {search.code && <p>{message(search.code)}</p>}
          {active && (
            <Button
              variant="outline"
              disabled={busy}
              onClick={() =>
                void run(async () => {
                  await client.cancelSkillSearch(
                    search.id,
                    search.etag,
                    key(`cancel:${search.id}:${search.revision}`),
                  );
                  setSearch(await client.skillSearch(search.id));
                })
              }
            >
              {m.cancel}
            </Button>
          )}
          {search.candidates
            .filter((c) => !search.ticket || c.id === search.ticket.candidateId)
            .map((c) => (
              <article key={c.id} className="min-w-0 space-y-1 border-t border-border pt-3">
                <strong>{c.name}</strong>
                {c.recommended && <> · {m.best}</>}
                {search.ticket?.candidateId === c.id && (
                  <>
                    {" "}
                    · <span>{m.selected}</span>
                  </>
                )}
                <p>{c.summary}</p>
                <p>
                  {c.source.url.startsWith("https://github.com/") ? (
                    <a className="underline" href={c.source.url} target="_blank" rel="noreferrer">
                      {c.source.owner}/{c.source.repo}
                    </a>
                  ) : (
                    <span>
                      {c.source.owner}/{c.source.repo}
                    </span>
                  )}{" "}
                  · {c.stars ?? m.none} {m.stars} · {m.license}: {c.license ?? m.none} · {m.updated}:{" "}
                  {c.updatedAt ? new Date(c.updatedAt).toLocaleDateString(locale) : m.none}
                </p>
                <Button
                  variant="outline"
                  disabled={busy || !!active}
                  onClick={() =>
                    void run(async () => {
                      await client.readSkillSearch(
                        search.id,
                        c.id,
                        search.etag,
                        key(`read:${search.id}:${c.id}:${search.revision}`),
                      );
                      delete keys.current[`read:${search.id}:${c.id}:${search.revision}`];
                      setSearch(await client.skillSearch(search.id));
                    })
                  }
                >
                  {m.read}
                </Button>
                {search.ticket?.candidateId === c.id && (
                  <>
                    <SkillTicket
                      key={`${search.id}:${search.ticket.candidateId}`}
                      search={search}
                      community={
                        <section className="min-w-0 space-y-2 rounded-md border border-border p-4">
                          <Button
                            variant="outline"
                            disabled={busy}
                            onClick={() =>
                              void run(async () => {
                                const cancelling = search.community?.state === "running";
                                const intent = `community:${cancelling ? "cancel" : "start"}:${search.id}:${search.revision}`;
                                if (cancelling)
                                  await client.cancelCommunitySkillSearch(
                                    search.id,
                                    search.etag,
                                    key(intent),
                                  );
                                else await client.communitySkillSearch(search.id, search.etag, key(intent));
                                delete keys.current[intent];
                                setSearch(await client.skillSearch(search.id));
                              })
                            }
                          >
                            {search.community?.state === "running" ? m.communityCancel : m.community}
                          </Button>
                          <p className="text-muted-foreground">{m.communityNote}</p>
                          {search.community?.state === "running" && <p role="status">{m.communityLoading}</p>}
                          {search.community?.state === "failed" && (
                            <p role="status">
                              {search.community.code ? message(search.community.code) : m.communityFailed}
                            </p>
                          )}
                          {search.community?.state === "ready" &&
                            (search.community.items.length ? (
                              <ul className="space-y-2">
                                {search.community.items.map((post, i) => (
                                  <li key={`${post.link}:${i}`}>
                                    <a
                                      href={post.link}
                                      target="_blank"
                                      rel="noreferrer"
                                      className="underline"
                                    >
                                      {post.title}
                                    </a>
                                    <p className="text-muted-foreground">
                                      {communitySource[post.source]} · {post.date ?? m.none}
                                      {post.points != null && ` · ${post.points} ${m.communityPoints}`}
                                      {post.comments != null && ` · ${post.comments} ${m.communityComments}`}
                                    </p>
                                  </li>
                                ))}
                              </ul>
                            ) : (
                              <p>{m.communityEmpty}</p>
                            ))}
                        </section>
                      }
                      stages={stages}
                      projects={projects}
                      onReload={setSearch}
                      onStale={setError}
                      onAdded={onAdded}
                    />
                  </>
                )}
              </article>
            ))}

          {search.ticket && search.candidates.length > 1 && (
            <details>
              <summary>
                {locale === "vi"
                  ? `Xem ứng viên khác (${search.candidates.length - 1})`
                  : `See other candidates (${search.candidates.length - 1})`}
              </summary>
              {search.candidates
                .filter((c) => c.id !== search.ticket?.candidateId)
                .map((c) => (
                  <article key={c.id} className="space-y-2 border-t border-border py-3">
                    <strong>{c.name}</strong>
                    <p>{c.summary}</p>
                    <p>
                      {c.source.url.startsWith("https://github.com/") ? (
                        <a className="underline" href={c.source.url} target="_blank" rel="noreferrer">
                          {c.source.owner}/{c.source.repo}
                        </a>
                      ) : (
                        <span>
                          {c.source.owner}/{c.source.repo}
                        </span>
                      )}{" "}
                      · {c.stars ?? m.none} {m.stars} · {m.license}: {c.license ?? m.none} · {m.updated}:{" "}
                      {c.updatedAt ? new Date(c.updatedAt).toLocaleDateString(locale) : m.none}
                    </p>
                    <Button
                      variant="outline"
                      disabled={busy || !!active}
                      onClick={() =>
                        void run(async () => {
                          const intent = `read:${search.id}:${c.id}:${search.revision}`;
                          await client.readSkillSearch(search.id, c.id, search.etag, key(intent));
                          delete keys.current[intent];
                          setSearch(await client.skillSearch(search.id));
                        })
                      }
                    >
                      {m.read}
                    </Button>
                  </article>
                ))}
            </details>
          )}
        </div>
      )}
    </section>
  );
}
