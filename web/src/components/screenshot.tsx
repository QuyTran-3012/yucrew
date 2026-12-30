"use client";
import { useState } from "react";
import { useLocale } from "@/lib/i18n/provider";
import { comparisonName } from "@/lib/comparison-key";
import {
  Dialog,
  DialogTrigger,
  DialogContent,
  DialogTitle,
  DialogDescription,
  DialogClose,
} from "@/components/ui/dialog";

export function Screenshot({
  src,
  sha256,
  comparisonKey,
}: {
  src: string | null;
  sha256: string;
  comparisonKey: string;
}) {
  const { locale } = useLocale();
  const [failed, setFailed] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const name = comparisonName(comparisonKey);
  const unavailable = locale === "vi" ? "Không có ảnh" : "Image not available";
  if (!src || failed)
    return (
      <p>
        {unavailable} · {sha256.slice(0, 12)}
      </p>
    );
  return (
    <Dialog>
      <DialogTrigger asChild>
        <button
          type="button"
          className="block min-h-6 w-full min-w-0 focus-visible:outline-3 focus-visible:outline-offset-3 focus-visible:outline-ring"
          aria-label={`${locale === "vi" ? "Phóng to" : "Enlarge"}: ${name}${loaded ? "" : ` · ${locale === "vi" ? "Đang tải ảnh…" : "Loading image…"}`}`}
        >
          {!loaded && <span>{locale === "vi" ? "Đang tải ảnh…" : "Loading image…"}</span>}
          {/* Ảnh có kích thước không biết trước. */}
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img
            src={src}
            alt={name}
            loading="lazy"
            onLoad={() => setLoaded(true)}
            onError={() => setFailed(true)}
            className="h-auto max-h-80 w-full object-contain"
          />
        </button>
      </DialogTrigger>
      <DialogContent className="max-h-[90vh] max-w-[90vw] overflow-auto">
        <DialogTitle>{name}</DialogTitle>
        <DialogDescription>{locale === "vi" ? "Ảnh chụp" : "Screenshot"}</DialogDescription>
        {/* eslint-disable-next-line @next/next/no-img-element */}
        <img src={src} alt={name} className="h-auto max-w-none" />
        <DialogClose>{locale === "vi" ? "Đóng" : "Close"}</DialogClose>
      </DialogContent>
    </Dialog>
  );
}
