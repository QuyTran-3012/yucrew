"use client";
import { Copy } from "lucide-react";
import { useT } from "@/lib/i18n/provider";
import { useAnnounce } from "./live-region";
import { Button } from "./ui/button";
export function CopyButton({ value }: { value: string }) {
  const t = useT();
  const announce = useAnnounce();
  return (
    <Button
      size="sm"
      variant="link"
      className="w-8 px-0 text-muted-foreground hover:text-foreground"
      aria-label={t("copy")}
      title={t("copy")}
      onClick={async () => {
        await navigator.clipboard.writeText(value);
        announce(t("copied"));
      }}
    >
      <Copy aria-hidden="true" size={14} />
    </Button>
  );
}
