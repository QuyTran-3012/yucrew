"use client";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { rowName } from "@/features/assignments/row-name";
import type { AssignmentRow } from "@/lib/assignments";
import { useLocale } from "@/lib/i18n/provider";
import { en, vi } from "./account-messages";

/** Hỏi lại trước khi tắt thứ đang được phân công. */
export function AccountOff({
  name,
  rows,
  onClose,
  onConfirm,
}: {
  name: string;
  rows: AssignmentRow[];
  onClose(): void;
  onConfirm(): void;
}) {
  const { locale } = useLocale();
  const m = locale === "vi" ? vi : en;
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="space-y-4">
        <DialogTitle className="text-xl font-semibold">{m.offTitle(name)}</DialogTitle>
        <DialogDescription>{m.offText}</DialogDescription>
        <ul className="list-disc space-y-1 pl-5 text-sm">
          {rows.map((row) => (
            <li key={`${row.scope}:${row.item}:${row.level}`}>
              {rowName(row, locale)}
              {row.choices.length === 1 && <span className="text-warning"> · {m.offLast}</span>}
            </li>
          ))}
        </ul>
        <div className="flex justify-end gap-2">
          <Button variant="outline" onClick={onClose}>
            {m.cancel}
          </Button>
          <Button onClick={onConfirm}>{m.offConfirm}</Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
