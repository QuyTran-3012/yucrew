import type { ComponentProps } from "react";
import { cn } from "@/lib/utils";
export function Table({ className, stacked, ...props }: ComponentProps<"table"> & { stacked?: boolean }) {
  return (
    <div className="min-w-0 overflow-x-auto">
      <table
        role="table"
        data-stacked={stacked ? "" : undefined}
        className={cn("w-full text-sm", className)}
        {...props}
      />
    </div>
  );
}
export function TableRow({ className, ...props }: ComponentProps<"tr">) {
  return <tr role="row" className={cn("h-11 border-b border-border", className)} {...props} />;
}
export function TableHead({ scope = "col", ...props }: ComponentProps<"th">) {
  return <th role={scope === "row" ? "rowheader" : "columnheader"} scope={scope} {...props} />;
}
export function TableCell({ label, ...props }: ComponentProps<"td"> & { label?: string }) {
  return <td role="cell" data-label={label} {...props} />;
}
