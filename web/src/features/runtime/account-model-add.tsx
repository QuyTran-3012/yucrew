"use client";
import { useId, useState } from "react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { useLocale } from "@/lib/i18n/provider";
import { en, vi } from "./account-messages";

export function AccountModelAdd({
  label,
  suggestions,
  onClose,
  onAdd,
}: {
  label: string;
  suggestions: string[];
  onClose(): void;
  onAdd(model: string): void;
}) {
  const { locale } = useLocale();
  const m = locale === "vi" ? vi : en;
  const id = useId();
  const [name, setName] = useState("");
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent>
        <DialogTitle className="text-xl font-semibold">
          {m.addModel}: {label}
        </DialogTitle>
        <DialogDescription className="mt-1 text-sm text-muted-foreground">{m.addModelNote}</DialogDescription>
        <form
          className="mt-4 grid gap-4"
          onSubmit={(event) => {
            event.preventDefault();
            if (name.trim()) onAdd(name.trim());
          }}
        >
          <label className="grid gap-2" htmlFor={`${id}-name`}>
            {m.modelName}
            <Input
              id={`${id}-name`}
              list={`${id}-list`}
              value={name}
              maxLength={200}
              autoComplete="off"
              spellCheck={false}
              onChange={(event) => setName(event.target.value)}
            />
          </label>
          <datalist id={`${id}-list`}>
            {suggestions.map((value) => (
              <option key={value} value={value} />
            ))}
          </datalist>
          <div className="flex justify-end gap-2">
            <Button type="button" variant="outline" onClick={onClose}>
              {m.cancel}
            </Button>
            <Button type="submit" disabled={!name.trim()}>
              {m.testAndAdd}
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}
