"use client";
import Link from "next/link";
import { ArrowUp, X } from "lucide-react";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { Select } from "@/components/ui/select";
import type { AssignmentOption, AssignmentRow } from "@/lib/assignments";
import { routeReason } from "@/lib/route-codes";
import { useLocale } from "@/lib/i18n/provider";
import { en, vi } from "./messages";

type Effort = "low" | "medium" | "high";
type Pair = { accountId: string; model: string; effort?: Effort | null };
const same = (a: Pair, b: Pair) => a.accountId === b.accountId && a.model === b.model;

export function AssignmentDialog({
  row,
  name,
  options,
  busy,
  onClose,
  onSave,
}: {
  row: AssignmentRow;
  name: string;
  options: AssignmentOption[];
  busy: boolean;
  onClose(): void;
  onSave(choices: Pair[]): void;
}) {
  const { locale } = useLocale();
  const m = locale === "vi" ? vi : en;
  const known = options.flatMap((o) => o.models.map((model) => ({ accountId: o.accountId, model })));
  const stored = row.revision > 0;
  const [picks, setPicks] = useState<(Pair | null)[]>(() =>
    stored ? row.choices.map(({ accountId, model, effort }) => ({ accountId, model, effort })) : [null],
  );
  // Lựa chọn đã lưu mà nay bị tắt hay gỡ vẫn hiện, kèm lý do, để người dùng tự bỏ.
  const gone = (stored ? row.choices : []).filter((c) => !known.some((k) => same(k, c)));
  const pairs = [...known, ...gone.map(({ accountId, model }) => ({ accountId, model }))];
  const chosen = picks.filter((p): p is Pair => p !== null);
  const set = (index: number, value: Pair | null) =>
    setPicks((old) => old.map((p, i) => (i === index ? value : p)));
  return (
    <Dialog open onOpenChange={(open) => !open && !busy && onClose()}>
      <DialogContent className="space-y-4">
        <DialogTitle className="text-xl font-semibold">
          {m.dialog}: {name}
        </DialogTitle>
        <ol className="space-y-3">
          {picks.map((pick, index) => (
            <li
              key={index}
              className="grid grid-cols-1 items-center gap-2 sm:grid-cols-[minmax(0,1fr)_minmax(10rem,0.8fr)_auto_auto]"
            >
              <Select
                aria-label={`${m.choice} ${index + 1}`}
                className="w-full"
                disabled={busy}
                value={pick ? pairs.findIndex((p) => same(p, pick)) : ""}
                onChange={(event) => {
                  if (event.target.value === "") return set(index, null);
                  const pair = pairs[Number(event.target.value)];
                  set(index, {
                    ...pair,
                    effort: pair.model.startsWith("claude-haiku") ? null : (pick?.effort ?? null),
                  });
                }}
              >
                <option value="">{m.pick}</option>
                {options
                  .filter((o) => o.models.length)
                  .map((o) => (
                    <optgroup key={o.accountId} label={o.label}>
                      {o.models.map((model) => {
                        const pair = { accountId: o.accountId, model };
                        return (
                          <option
                            key={model}
                            value={pairs.findIndex((p) => same(p, pair))}
                            disabled={picks.some((p, i) => i !== index && p !== null && same(p, pair))}
                          >
                            {o.label} · {model}
                          </option>
                        );
                      })}
                    </optgroup>
                  ))}
                {gone.map((c) => (
                  <option
                    key={`${c.accountId}:${c.model}`}
                    value={pairs.findIndex((p) => same(p, c))}
                    disabled={pick === null || !same(pick, c)}
                  >
                    {c.accountLabel ?? m.removed} · {c.model} ({routeReason(c.code ?? "model_off", locale)})
                  </option>
                ))}
              </Select>
              <div className="min-w-0">
                <Select
                  aria-label={`${m.effort} ${index + 1}`}
                  className="w-full"
                  disabled={busy || !pick || pick.model.startsWith("claude-haiku")}
                  value={pick?.effort ?? ""}
                  onChange={(event) =>
                    set(
                      index,
                      pick ? { ...pick, effort: (event.target.value || null) as Effort | null } : null,
                    )
                  }
                >
                  <option value="">{m.effortDefault}</option>
                  <option value="low">{m.effortLow}</option>
                  <option value="medium">{m.effortMedium}</option>
                  <option value="high">{m.effortHigh}</option>
                </Select>
                {pick?.model.startsWith("claude-haiku") && (
                  <p className="mt-1 text-xs text-muted-foreground">{m.effortUnsupported}</p>
                )}
              </div>
              <Button
                variant="ghost"
                size="icon"
                disabled={busy || index === 0}
                aria-label={`${m.up} ${index + 1}`}
                onClick={() =>
                  setPicks((old) => {
                    const next = [...old];
                    [next[index - 1], next[index]] = [next[index], next[index - 1]];
                    return next;
                  })
                }
              >
                <ArrowUp size={16} aria-hidden="true" />
              </Button>
              <Button
                variant="ghost"
                size="icon"
                disabled={busy || picks.length === 1}
                aria-label={`${m.remove} ${index + 1}`}
                onClick={() => setPicks((old) => old.filter((_, i) => i !== index))}
              >
                <X size={16} aria-hidden="true" />
              </Button>
            </li>
          ))}
        </ol>
        <Button
          variant="outline"
          size="sm"
          disabled={busy || picks.includes(null) || picks.length >= Math.min(20, pairs.length)}
          onClick={() => setPicks((old) => [...old, null])}
        >
          {m.add}
        </Button>
        <DialogDescription className="text-sm text-muted-foreground">
          {m.onlyOn}{" "}
          <Link className="text-link underline" href="/workspace/runtime">
            {m.turnOn}
          </Link>
          .
        </DialogDescription>
        <div className="flex flex-wrap justify-end gap-2">
          <Button variant="ghost" disabled={busy || !stored} onClick={() => onSave([])}>
            {row.scope === "stage" ? m.toRole : m.toAutomatic}
          </Button>
          <Button variant="outline" disabled={busy} onClick={onClose}>
            {m.cancel}
          </Button>
          <Button
            disabled={busy || !chosen.length}
            onClick={() =>
              onSave(
                chosen.map(({ accountId, model, effort }) => ({
                  accountId,
                  model,
                  ...(effort ? { effort } : {}),
                })),
              )
            }
          >
            {m.save}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
