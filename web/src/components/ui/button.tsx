import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "@/lib/utils";
import type { ComponentProps } from "react";
export const buttonVariants = cva(
  "inline-flex items-center justify-center gap-2 whitespace-nowrap rounded-md px-4 text-sm font-medium focus-visible:outline-3 focus-visible:outline-offset-3 focus-visible:outline-ring disabled:pointer-events-none disabled:opacity-50",
  {
    variants: {
      variant: {
        default: "bg-primary text-primary-foreground hover:bg-primary-hover",
        outline: "border border-input hover:bg-accent",
        secondary: "bg-secondary text-secondary-foreground hover:bg-accent",
        ghost: "hover:bg-accent",
        link: "relative text-link underline-offset-4 hover:underline after:absolute after:inset-x-0 after:top-1/2 after:min-h-(--control-height-sm) after:-translate-y-1/2 after:content-['']",
        destructive: "bg-danger-surface text-danger",
      },
      size: {
        default: "h-(--control-height)",
        sm: "h-(--control-height-sm) px-3",
        icon: "size-(--control-height-sm) p-0",
      },
    },
    compoundVariants: [{ variant: "link", class: "h-auto p-0" }],
    defaultVariants: { variant: "default", size: "default" },
  },
);
export function Button({
  className,
  variant,
  size,
  type = "button",
  ...props
}: ComponentProps<"button"> & VariantProps<typeof buttonVariants>) {
  return <button type={type} className={cn(buttonVariants({ variant, size }), className)} {...props} />;
}
