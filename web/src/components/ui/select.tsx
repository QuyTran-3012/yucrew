import { ChevronDown } from "lucide-react";
import type { ComponentProps, ReactNode } from "react";
import { cn } from "@/lib/utils";

export function Select({
  className,
  size = "default",
  ...props
}: Omit<ComponentProps<"select">, "size"> & { size?: "default" | "sm" }) {
  return (
    <span className="relative inline-grid max-w-full min-w-0 align-middle has-[>select.w-full]:w-full has-[>select.absolute]:absolute has-[>select.absolute]:inset-0 has-[>select.absolute]:h-full has-[>select.opacity-0]:opacity-0 xl:has-[>select.opacity-0]:opacity-100">
      <select
        data-slot="select"
        className={cn(
          "min-w-0 max-w-full appearance-none truncate rounded-md border border-input bg-background py-0 pr-10 pl-3 text-sm hover:bg-accent focus-visible:outline-3 focus-visible:outline-offset-3 focus-visible:outline-ring disabled:opacity-50 aria-invalid:border-danger",
          size === "sm" ? "h-(--control-height-sm)" : "h-(--control-height)",
          className,
        )}
        {...props}
      />
      <ChevronDown
        aria-hidden="true"
        className="pointer-events-none absolute right-3 top-1/2 size-4 -translate-y-1/2 text-muted-foreground"
      />
    </span>
  );
}

// Có htmlFor thì nhãn đứng riêng, để tên của ô chọn chỉ là chữ của nhãn.
export function SelectField({
  label,
  layout,
  htmlFor,
  children,
  className,
}: {
  label: ReactNode;
  layout: "inline" | "stacked";
  htmlFor?: string;
  children: ReactNode;
  className?: string;
}) {
  const classes = cn(
    layout === "inline"
      ? "inline-flex max-w-full min-w-0 items-center gap-2 [&_select]:min-w-36"
      : "grid min-w-0 gap-2 [&>span]:w-full [&_select]:w-full",
    className,
  );
  if (htmlFor)
    return (
      <div className={classes}>
        <label htmlFor={htmlFor}>{label}</label>
        {children}
      </div>
    );
  return (
    <label className={classes}>
      {label}
      {children}
    </label>
  );
}
