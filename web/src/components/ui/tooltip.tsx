"use client";
import * as Primitive from "@radix-ui/react-tooltip";
import type { ComponentProps } from "react";
import { cn } from "@/lib/utils";
export const TooltipProvider = Primitive.Provider;
export const Tooltip = Primitive.Root;
export const TooltipTrigger = Primitive.Trigger;
export function TooltipContent({ className, ...props }: ComponentProps<typeof Primitive.Content>) {
  return (
    <Primitive.Portal>
      <Primitive.Content
        className={cn(
          "rounded-md bg-popover px-3 py-2 text-xs text-popover-foreground shadow-overlay",
          className,
        )}
        {...props}
      />
    </Primitive.Portal>
  );
}
