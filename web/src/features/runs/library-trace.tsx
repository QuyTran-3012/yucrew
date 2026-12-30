"use client";
import Link from "next/link";
import { useEffect, useState } from "react";
import { useLocale } from "@/lib/i18n/provider";
import { useStudio } from "@/lib/studio-provider";
import type { ContextAttempt } from "@/lib/studio-client";
import { libraryText } from "./messages";

export function LibraryTrace({ attempt }: { attempt: ContextAttempt }) {
  const { locale } = useLocale();
  const { client } = useStudio();
  const m = libraryText[locale];
  const [owner, setOwner] = useState(false);
  useEffect(() => {
    let live = true;
    let generation = 0;
    const refresh = () => {
      setOwner(false);
      const current = ++generation;
      void client?.viewerKind().then(
        (kind) => {
          if (live && current === generation) setOwner(kind === "owner");
        },
        () => {
          if (live && current === generation) setOwner(false);
        },
      );
    };
    refresh();
    window.addEventListener("focus", refresh);
    return () => {
      live = false;
      window.removeEventListener("focus", refresh);
    };
  }, [client]);
  const entries = attempt.library ?? [];
  const omitted = attempt.libraryOmitted ?? [];
  const more = locale === "vi" ? "Xem thêm" : "Show more";
  const entryList = entries.map((entry, i) => (
    <li key={`${entry.id}-${i}`}>
      <span>{m.kinds[entry.kind]} · </span>
      {owner ? (
        <Link
          className="text-link underline"
          href={`/library?${new URLSearchParams({ release: entry.releaseDigest, item: entry.id })}`}
        >
          {entry.id}
        </Link>
      ) : (
        entry.id
      )}
      {` · ${m.release}: ${entry.version ?? m.unknown} · ${m.folders}: ${entry.scopes.map((scope) => scope.path).join(", ") || m.unknown} · ${entry.tokens} ${m.tokens}`}
      {entry.revokedRights && <p>{m.withdrawn}</p>}
      {entry.outdated && <p>{m.outdated}</p>}
    </li>
  ));
  const omissionList = omitted.map((entry, i) => (
    <li key={`${entry.id}-${i}`}>
      {entry.id} ·{" "}
      {Object.hasOwn(m.reasons, entry.reason) ? m.reasons[entry.reason as keyof typeof m.reasons] : m.unknown}
    </li>
  ));
  return (
    <section className="space-y-2 min-w-0 break-words">
      <h4 className="font-semibold">{locale === "vi" ? "Đã dùng từ Library" : "Used from Library"}</h4>
      <p>
        {locale === "vi"
          ? "Hướng dẫn stack đã được xem xét, giống nhau cho mọi project."
          : "Reviewed stack guidance, the same for every project."}
      </p>
      {!entries.length && !omitted.length ? (
        <p>{locale === "vi" ? "Chưa có số liệu" : "No data"}</p>
      ) : (
        <>
          <h5 className="font-semibold">{m.given}</h5>
          {entryList.slice(0, 5).length > 0 && <ul className="space-y-2">{entryList.slice(0, 5)}</ul>}
          {entryList.length > 5 && (
            <details>
              <summary className="cursor-pointer">
                {more} ({entryList.length - 5})
              </summary>
              <ul className="space-y-2">{entryList.slice(5)}</ul>
            </details>
          )}
          {entries.length > 0 && (
            <p>
              {m.total}: {entries.reduce((sum, entry) => sum + entry.tokens, 0)}
            </p>
          )}
          {omitted.length > 0 && (
            <>
              <h5 className="font-semibold">{m.omitted}</h5>
              <ul>{omissionList.slice(0, 5)}</ul>
              {omissionList.length > 5 && (
                <details>
                  <summary className="cursor-pointer">
                    {more} ({omissionList.length - 5})
                  </summary>
                  <ul>{omissionList.slice(5)}</ul>
                </details>
              )}
            </>
          )}
        </>
      )}
    </section>
  );
}
