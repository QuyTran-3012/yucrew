"use client";
import * as Primitive from "@radix-ui/react-tabs";
import type { ComponentProps } from "react";
import { cn } from "@/lib/utils";
export const Tabs = Primitive.Root;
export const TabsList = Primitive.List;
export const TabsContent = Primitive.Content;
export function TabsTrigger({ className, ...props }: ComponentProps<typeof Primitive.Trigger>) {
  return (
    <Primitive.Trigger
      className={cn(
        "h-(--control-height) rounded-md px-3 text-sm data-[state=active]:bg-selected data-[state=active]:text-selected-foreground focus-visible:outline-3 focus-visible:outline-offset-3 focus-visible:outline-ring",
        className,
      )}
      {...props}
    />
  );
}
