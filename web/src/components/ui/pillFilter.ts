import { cn } from "@/lib/utils";

/** A filter `<Select>` styled as a rounded pill: teal-tinted while a non-default value is active. */
export const pillFilter = (active: boolean) =>
  cn(
    "w-auto min-w-0 max-w-[12rem] rounded-full font-medium",
    active && "border-transparent bg-accent font-semibold text-primary",
  );
