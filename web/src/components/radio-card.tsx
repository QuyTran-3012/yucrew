import type { ComponentProps, ReactNode } from "react";
import { Input } from "@/components/ui/input";
export function RadioCard({ children, ...props }: ComponentProps<"input"> & { children: ReactNode }) {
  return (
    <label
      className={`flex cursor-pointer items-start gap-3 rounded-md border p-3 ${props.checked ? "border-primary bg-selected" : "border-border"}`}
    >
      <Input {...props} type="radio" className="mt-1 h-4 w-4" />
      <span>{children}</span>
    </label>
  );
}
