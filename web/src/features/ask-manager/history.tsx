import { useCallback, useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { useLocale } from "@/lib/i18n/provider";
import { useStudio } from "@/lib/studio-provider";
import type { AskConversationPage } from "@/lib/ask-manager";

type Item = AskConversationPage["items"][number];
export function History({
  project,
  open,
  deleted,
}: {
  project: string | null;
  open(id: string): void;
  deleted(id: string): void;
}) {
  const { client } = useStudio();
  const { locale } = useLocale();
  const vi = locale === "vi";
  const [items, setItems] = useState<Item[] | null>(null);
  const [cursor, setCursor] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(false);
  const [confirm, setConfirm] = useState<string | null>(null);
  const [kept, setKept] = useState<string | null>(null); // Giữ lại xong thì trả con trỏ về nút Xóa
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState(false);
  const key = useRef<string | null>(null);
  const generation = useRef(0);
  const load = useCallback(
    async (next: string | null, gen: number) => {
      setLoading(true);
      setError(false);
      try {
        if (!client) throw new Error();
        const page = await client.askConversations({ projectId: project, cursor: next });
        if (generation.current !== gen) return;
        setItems((previous) => (next === null ? page.items : [...(previous ?? []), ...page.items]));
        setCursor(page.nextCursor);
      } catch {
        if (generation.current === gen) setError(true);
      } finally {
        if (generation.current === gen) setLoading(false);
      }
    },
    [client, project],
  );
  useEffect(() => {
    const current = generation;
    const gen = ++current.current;
    queueMicrotask(() => {
      if (generation.current === gen) void load(null, gen);
    });
    return () => {
      current.current++;
    };
  }, [load]);
  async function remove(id: string) {
    if (!client || deleting) return;
    setDeleting(true);
    setDeleteError(false);
    const gen = generation.current;
    key.current ??= crypto.randomUUID();
    try {
      const result = await client.deleteAsk({ conversationId: id, key: key.current });
      if (generation.current !== gen) return;
      if (result.kind !== "recorded" && result.kind !== "not_found") throw new Error();
      setItems((current) => current?.filter((item) => item.id !== id) ?? null);
      setConfirm(null);
      key.current = null;
      deleted(id);
    } catch {
      if (generation.current === gen) setDeleteError(true);
    } finally {
      if (generation.current === gen) setDeleting(false);
    }
  }
  return (
    <div className="grid gap-4">
      <h3 className="font-semibold">{vi ? "Các cuộc đã lưu" : "Past chats"}</h3>
      {items?.length ? (
        <ul className="grid gap-2">
          {items.map((item) => {
            const name = item.title || (vi ? "Không còn khả dụng" : "Not available any more");
            return (
              <li
                key={item.id}
                className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-border p-3"
              >
                <span className="min-w-0 break-words">
                  {name}
                  <br />
                  <time className="text-muted-foreground" dateTime={item.updatedAt}>
                    {new Date(item.updatedAt).toLocaleString(locale)}
                  </time>
                </span>
                {confirm === item.id ? (
                  <div key="confirm" className="flex flex-wrap items-center gap-2">
                    <span>{vi ? "Xóa cuộc trò chuyện này?" : "Delete this chat?"}</span>
                    <Button
                      variant="outline"
                      size="sm"
                      disabled={deleting}
                      onClick={() => void remove(item.id)}
                    >
                      {vi ? "Xóa" : "Delete"}
                    </Button>
                    <Button
                      autoFocus
                      variant="outline"
                      size="sm"
                      disabled={deleting}
                      onClick={() => {
                        setKept(item.id);
                        setConfirm(null);
                        setDeleteError(false);
                        key.current = null;
                      }}
                    >
                      {vi ? "Giữ lại" : "Keep"}
                    </Button>
                  </div>
                ) : (
                  <div key="actions" className="flex gap-2">
                    <Button
                      variant="outline"
                      size="sm"
                      aria-label={`${vi ? "Mở" : "Open"}: ${name}`}
                      onClick={() => open(item.id)}
                    >
                      {vi ? "Mở" : "Open"}
                    </Button>
                    <Button
                      autoFocus={kept === item.id}
                      aria-label={`${vi ? "Xóa" : "Delete"}: ${name}`}
                      variant="outline"
                      size="sm"
                      onClick={() => {
                        setConfirm(item.id);
                        key.current = null;
                        setDeleteError(false);
                      }}
                    >
                      {vi ? "Xóa" : "Delete"}
                    </Button>
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      ) : items && !loading && !error ? (
        <p>{vi ? "Chưa có số liệu" : "No data"}</p>
      ) : null}
      {loading && <p role="status">{vi ? "Đang tải…" : "Loading…"}</p>}
      {error && (
        <div role="alert">
          {vi ? "Không tải được lịch sử." : "Could not load history."}{" "}
          <Button
            variant="outline"
            size="sm"
            onClick={() => void load(items ? cursor : null, generation.current)}
          >
            {vi ? "Thử lại" : "Try again"}
          </Button>
        </div>
      )}
      {deleteError && (
        <div role="alert">
          {vi ? "Không xóa được cuộc trò chuyện. Hãy thử lại." : "Could not delete the chat. Try again."}
        </div>
      )}
      {cursor && !loading && !error && (
        <div>
          <Button variant="outline" size="sm" onClick={() => void load(cursor, generation.current)}>
            {vi ? "Hiện thêm" : "Show more"}
          </Button>
        </div>
      )}
      <small className="text-muted-foreground">
        {vi ? "Cuộc trò chuyện tự xóa sau 30 ngày." : "Chats are deleted after 30 days."}
      </small>
    </div>
  );
}
