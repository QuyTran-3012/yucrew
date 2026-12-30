"use client";
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { useLocale } from "@/lib/i18n/provider";
import { en, vi } from "./account-messages";

export function AccountRemove({
  label,
  last,
  busy,
  onClose,
  onConfirm,
}: {
  label: string;
  last: boolean;
  busy: boolean;
  onClose(): void;
  onConfirm(): void;
}) {
  const { locale } = useLocale();
  const m = locale === "vi" ? vi : en;
  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
    >
      <DialogContent className="space-y-4" aria-describedby={undefined}>
        <DialogTitle className="text-xl font-semibold">
          {locale === "vi" ? `Xóa ${label}?` : `Remove ${label}?`}
        </DialogTitle>
        <p>{m.removeText}</p>
        {last && <p>{m.wait}</p>}
        <div className="flex justify-end gap-2">
          <Button variant="outline" size="sm" onClick={onClose}>
            {m.cancel}
          </Button>
          <Button
            variant="destructive"
            size="sm"
            disabled={busy}
            onClick={onConfirm}
            aria-label={`${m.removeAccount} ${label}`}
          >
            {m.removeAccount}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
