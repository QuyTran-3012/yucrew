import type { ComponentProps } from "react";
import { cn } from "@/lib/utils";
export function Alert({ className, ...props }: ComponentProps<"div">) {
  return (
    <div
      role="alert"
      className={cn("rounded-md border border-danger bg-danger-surface p-4 text-danger", className)}
      {...props}
    />
  );
}
