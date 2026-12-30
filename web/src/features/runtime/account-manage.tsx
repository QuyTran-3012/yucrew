"use client";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog";
import { Select, SelectField } from "@/components/ui/select";
import { useLocale } from "@/lib/i18n/provider";
import type { components } from "@/generated/api";
import { en, vi } from "./account-messages";

export function AccountManage({
  account,
  first,
  locked,
  onClose,
  onParallel,
  onFirst,
  onEnabled,
  onRemove,
}: {
  account: components["schemas"]["ManagedAccountView"];
  first: boolean;
  locked: boolean;
  onClose(): void;
  onParallel(value: number): void;
  onFirst(): void;
  onEnabled(): void;
  onRemove(): void;
}) {
  const { locale } = useLocale();
  const m = locale === "vi" ? vi : en;
  const [parallel, setParallel] = useState(String(account.maxParallel));
  const label = (text: string) => `${text} ${account.label}`;
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="space-y-4" aria-describedby={undefined}>
        <DialogTitle className="text-xl font-semibold">{account.label}</DialogTitle>
        <SelectField label={m.parallel} layout="stacked">
          <Select
            aria-label={label(m.parallel)}
            value={parallel}
            disabled={locked}
            onChange={(event) => setParallel(event.target.value)}
          >
            {[1, 2, 3, 4].map((n) => (
              <option key={n}>{n}</option>
            ))}
          </Select>
        </SelectField>
        <div className="flex flex-wrap gap-2">
          {!first && (
            <Button
              variant="outline"
              size="sm"
              disabled={locked}
              aria-label={label(m.first)}
              onClick={onFirst}
            >
              {m.first}
            </Button>
          )}
          <Button
            variant="outline"
            size="sm"
            disabled={locked}
            aria-label={label(account.enabled ? m.turnOff : m.on)}
            onClick={onEnabled}
          >
            {account.enabled ? m.turnOff : m.on}
          </Button>
          <Button
            variant="outline"
            size="sm"
            disabled={locked || account.busy}
            aria-label={label(m.remove)}
            onClick={onRemove}
          >
            {m.remove}
          </Button>
        </div>
        {account.busy && <p className="text-sm text-muted-foreground">{m.busy}</p>}
        <div className="flex justify-end gap-2">
          <Button variant="outline" onClick={onClose}>
            {m.cancel}
          </Button>
          <Button
            disabled={locked}
            onClick={() =>
              Number(parallel) === account.maxParallel ? onClose() : onParallel(Number(parallel))
            }
          >
            {m.save}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
