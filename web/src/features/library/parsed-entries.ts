import { useMemo } from "react";
import type { components } from "@/generated/api";
import * as content from "./content";

type Item = components["schemas"]["ItemView"];
type Parsed = ReturnType<typeof content.parseItem>;
const empty: Item[] = [];
function createCache() {
  let cache = new Map<string, { content: string | null; value: Parsed }>();
  return (items: Item[]) => {
    const result = new Map<string, Parsed>();
    const next = new Map<string, { content: string | null; value: Parsed }>();
    for (const item of items) {
      if (item.state === "revoked_rights") continue;
      const key = JSON.stringify([item.digest, item.id, item.kind]);
      const old = cache.get(key);
      const entry =
        old && old.content === item.content ? old : { content: item.content, value: content.parseItem(item) };
      next.set(key, entry);
      result.set(item.id, entry.value);
    }
    cache = next;
    return result;
  };
}
export function useParsedEntries(items: Item[] | undefined): Map<string, Parsed> {
  const parse = useMemo(() => createCache(), []);
  return useMemo(() => parse(items ?? empty), [items, parse]);
}
