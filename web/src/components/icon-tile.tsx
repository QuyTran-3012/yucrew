import type { LucideIcon } from "lucide-react";

const tones = {
  brand: "bg-selected text-link",
  info: "bg-info-surface text-info",
  success: "bg-success-surface text-success",
  warning: "bg-warning-surface text-warning",
  danger: "bg-danger-surface text-danger",
  neutral: "bg-secondary text-muted-foreground",
};

export function IconTile({
  icon: Icon,
  tone,
  size = "md",
}: {
  icon: LucideIcon;
  tone: keyof typeof tones;
  size?: "sm" | "md";
}) {
  return (
    <span
      className={`inline-flex shrink-0 items-center justify-center rounded-[10px] ${size === "sm" ? "size-[30px]" : "size-9"} ${tones[tone]}`}
    >
      <Icon aria-hidden="true" size={18} />
    </span>
  );
}
