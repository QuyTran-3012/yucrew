import type { ComponentProps } from "react";
import { cn } from "@/lib/utils";

/** Công tắc bật/tắt có hiệu lực ngay. Tên lấy từ `aria-label` hoặc từ `children`. */
export function Switch({
  checked,
  className,
  children,
  ...props
}: Omit<ComponentProps<"button">, "type" | "role"> & { checked: boolean }) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      className={cn(
        "flex min-h-8 shrink-0 items-center gap-2 rounded-md text-sm focus-visible:outline-3 focus-visible:outline-offset-3 focus-visible:outline-ring disabled:opacity-50",
        className,
      )}
      {...props}
    >
      <span
        aria-hidden="true"
        className={cn(
          "flex h-[22px] w-[38px] shrink-0 items-center rounded-full border p-0.5",
          checked ? "justify-end border-primary bg-primary" : "border-input",
        )}
      >
        <span
          className={cn("size-4 rounded-full", checked ? "bg-primary-foreground" : "bg-muted-foreground")}
        />
      </span>
      {children}
    </button>
  );
}
