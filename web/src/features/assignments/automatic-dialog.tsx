"use client";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { Select, SelectField } from "@/components/ui/select";
import type { AssignmentOption, AutomaticModel } from "@/lib/assignments";
import { useLocale } from "@/lib/i18n/provider";
import { en, vi } from "./messages";

export function AutomaticDialog({
  models,
  options,
  busy,
  onClose,
  onSave,
}: {
  models: AutomaticModel[];
  options: AssignmentOption[];
  busy: boolean;
  onClose(): void;
  onSave(changes: AutomaticModel[]): void;
}) {
  const { locale } = useLocale();
  const m = locale === "vi" ? vi : en;
  const shown = (item: AutomaticModel) => (item.source === "owner" ? (item.model ?? "") : "");
  const [values, setValues] = useState(() => models.map(shown));
  return (
    <Dialog open onOpenChange={(open) => !open && !busy && onClose()}>
      <DialogContent className="space-y-4">
        <DialogTitle className="text-xl font-semibold">{m.autoTitle}</DialogTitle>
        <DialogDescription className="text-sm text-muted-foreground">{m.autoText}</DialogDescription>
        <div className="grid gap-4 sm:grid-cols-2">
          {models.map((item, index) => {
            const on = options.filter((o) => o.cli === item.cli).flatMap((o) => o.models);
            const names = [...new Set([...on, values[index]])].filter(Boolean).sort();
            return (
              <SelectField
                key={`${item.cli}:${item.tier}`}
                layout="stacked"
                label={`${item.cli === "claude" ? "Claude" : "Codex"}, ${(item.tier === "cheap" ? m.light : m.hardWork).toLowerCase()}`}
              >
                <Select
                  className="w-full"
                  disabled={busy}
                  value={values[index]}
                  onChange={(event) =>
                    setValues((old) => old.map((v, i) => (i === index ? event.target.value : v)))
                  }
                >
                  <option value="">
                    {m.keepDefault}
                    {item.source === "default" && item.model ? ` (${item.model})` : ""}
                  </option>
                  {names.map((model) => (
                    <option key={model}>{model}</option>
                  ))}
                </Select>
              </SelectField>
            );
          })}
        </div>
        <div className="flex justify-end gap-2">
          <Button variant="outline" disabled={busy} onClick={onClose}>
            {m.cancel}
          </Button>
          <Button
            disabled={busy}
            onClick={() =>
              onSave(
                models.flatMap((item, index) =>
                  values[index] === shown(item) ? [] : [{ ...item, model: values[index] || null }],
                ),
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
