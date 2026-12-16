import * as Collapsible from "@radix-ui/react-collapsible";
import { ChevronDown } from "lucide-react";
import { useState, type ReactNode } from "react";
import { cn } from "@/lib/utils";

/**
 * Progressive-disclosure container: collapsed by default so newcomers see a
 * simple form, while advanced options stay one click away.
 */
export function Disclosure({
  label = "Advanced options",
  children,
  defaultOpen = false,
  forceOpen = false,
  open: controlledOpen,
  onOpenChange,
}: {
  label?: ReactNode;
  children: ReactNode;
  defaultOpen?: boolean;
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  // Pinned-open regardless of the toggle — for print/report contexts where the
  // reader can't click to expand collapsed content on paper. When set, the toggle
  // chevron is hidden since it can't do anything.
  forceOpen?: boolean;
}) {
  const [internalOpen, setOpen] = useState(defaultOpen);
  const shown = forceOpen || (controlledOpen ?? internalOpen);
  return (
    <Collapsible.Root open={shown} onOpenChange={(next) => {
      if (controlledOpen === undefined) setOpen(next);
      onOpenChange?.(next);
    }} className="rounded-xl border bg-card">
      <Collapsible.Trigger
        disabled={forceOpen}
        className="flex w-full items-center justify-between px-3 py-2 text-sm font-medium text-muted-foreground transition-colors hover:text-foreground"
      >
        {label}
        {!forceOpen && (
          <ChevronDown className={cn("size-4 transition-transform", shown && "rotate-180")} />
        )}
      </Collapsible.Trigger>
      <Collapsible.Content className="space-y-4 px-3 pb-3">{children}</Collapsible.Content>
    </Collapsible.Root>
  );
}
