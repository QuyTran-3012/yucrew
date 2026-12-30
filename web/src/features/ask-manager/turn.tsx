import { useState } from "react";
import Link from "next/link";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Alert } from "@/components/ui/alert";
import { useStudio } from "@/lib/studio-provider";
import { useLocale } from "@/lib/i18n/provider";
import { formatTokens } from "@/lib/format";
import type { AskQuestion } from "@/lib/ask-manager";
import { Results } from "./results";
import { messages, reasonMessage } from "./messages";

export function Turn({
  question,
  screen,
  stop,
  again,
}: {
  question: AskQuestion;
  screen: string;
  stop: (id: string) => void;
  again: () => void;
}) {
  const { client } = useStudio();
  const { locale } = useLocale();
  const m = messages[locale];
  const [error, setError] = useState<"unavailable" | "clipboard" | null>(null);
  const date = (value: string) =>
    new Intl.DateTimeFormat(locale === "vi" ? "vi-VN" : "en-US", {
      dateStyle: "medium",
      timeStyle: "short",
    }).format(new Date(value));
  const markdown = async (download: boolean) => {
    let file: { text: string; name: string };
    try {
      if (!client) throw new Error();
      file = await client.askMarkdown(question.id);
    } catch {
      setError("unavailable");
      return;
    }
    try {
      if (download) {
        const url = URL.createObjectURL(new Blob([file.text], { type: "text/markdown" }));
        const link = document.createElement("a");
        link.href = url;
        link.download = file.name;
        link.click();
        URL.revokeObjectURL(url);
      } else await navigator.clipboard.writeText(file.text);
      setError(null);
    } catch {
      setError(download ? "unavailable" : "clipboard");
    }
  };
  return (
    <article className="grid min-w-0 grid-cols-[minmax(0,1fr)] gap-3">
      {!question.hidden && (
        <p className="justify-self-end max-w-[85%] rounded-lg bg-selected px-3 py-2 text-selected-foreground break-words">
          <span className="sr-only">{m.you}: </span>
          {question.text}
        </p>
      )}
      {question.hidden ? (
        <p>{m.hidden}</p>
      ) : ["queued", "running"].includes(question.state) ? (
        <>
          <div role="status">
            <Badge>{m.working}</Badge>
            {question.reason === "busy" && <p>{reasonMessage("busy", locale)}</p>}
          </div>
          <div>
            <Button variant="outline" size="sm" onClick={() => stop(question.id)}>
              {m.stop}
            </Button>
          </div>
          <Results question={question} screen={screen} />
        </>
      ) : question.state === "cancelled" ? (
        <p>{m.stopped}</p>
      ) : question.state === "failed" ? (
        <Alert>
          <p>{reasonMessage(question.reason, locale)}</p>
          <p>{m.kept}</p>
          {["no_account", "needs_signin", "key", "money", "model_missing", "model_off"].includes(
            question.reason ?? "",
          ) && (
            <Link href="/workspace/runtime" className="underline">
              {locale === "vi" ? "Tài khoản và model" : "Accounts & models"}
            </Link>
          )}
          {question.text &&
            question.kind !== "quick" &&
            question.kind !== "report" &&
            question.reason !== "provider_unclear" && (
              <div>
                <Button variant="outline" size="sm" onClick={again}>
                  {m.tryAgain}
                </Button>
              </div>
            )}
        </Alert>
      ) : (
        <>
          <Results question={question} screen={screen} />
          {question.answer && (
            <>
              <div className="flex flex-wrap justify-between gap-2 text-sm text-muted-foreground">
                <span>
                  {question.reusedAt ? (
                    <>
                      {m.saved} {date(question.reusedAt)}. {m.unchanged}
                    </>
                  ) : (
                    <>
                      {question.answer.asOf && (
                        <>
                          {m.asOf} {date(question.answer.asOf)} ·{" "}
                        </>
                      )}
                      {question.kind === "quick"
                        ? m.noAI
                        : question.tokens === null
                          ? m.unknown
                          : `${formatTokens(question.tokens, locale)} ${locale === "vi" ? "token" : "tokens"}`}
                    </>
                  )}
                </span>
                {question.reusedAt &&
                  question.text &&
                  question.kind !== "quick" &&
                  question.kind !== "report" && (
                    <Button variant="outline" size="sm" onClick={again}>
                      {m.again}
                    </Button>
                  )}
              </div>
              {question.kind === "report" && (
                <div className="flex gap-2">
                  <Button variant="outline" size="sm" onClick={() => void markdown(false)}>
                    {m.copy}
                  </Button>
                  <Button variant="outline" size="sm" onClick={() => void markdown(true)}>
                    {m.download}
                  </Button>
                </div>
              )}
            </>
          )}
        </>
      )}
      {error && <Alert>{error === "clipboard" ? m.clipboard : m.unavailable}</Alert>}
    </article>
  );
}
