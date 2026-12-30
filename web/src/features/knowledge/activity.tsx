"use client";
import { useStudio } from "@/lib/studio-provider";
import { eventSentence } from "./codes";
import { Card, useMessages } from "./parts";

/** Các sự kiện tri thức mới nhất của project, lấy từ snapshot đã có. */
export function Activity() {
  const { snapshot } = useStudio();
  const { m, locale, time } = useMessages();
  const events = (snapshot?.events ?? [])
    .filter((event) => event.type.startsWith("knowledge."))
    .slice(-5)
    .reverse();
  if (!events.length) return null;
  return (
    <Card title={m.activity}>
      <ul className="space-y-1">
        {events.map((event) => {
          const payload = event.payload as Record<string, unknown>;
          return (
            <li key={event.stream_seq}>
              {eventSentence(locale, event.type, payload)}
              {typeof payload.at === "string" && (
                <span className="text-muted-foreground"> {time(payload.at)}</span>
              )}
            </li>
          );
        })}
      </ul>
    </Card>
  );
}
