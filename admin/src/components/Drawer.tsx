import { type ReactNode, useEffect, useId, useRef } from "react";
import { Button, cx, focusable, isTopDialog } from "@/components/ui";

export interface DrawerProps {
  open: boolean;
  title: string;
  onClose: () => void;
  children: ReactNode;
  width?: "md" | "lg";
}

export function Drawer({ open, title, onClose, children, width = "md" }: DrawerProps) {
  const titleId = useId();
  const panel = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    (focusable(panel.current)[0] ?? panel.current)?.focus();
    return () => {
      if (opener?.isConnected) opener.focus();
    };
  }, [open]);
  // On the document, not the panel: a Drawer stays open after an action, so the focused control
  // can unmount and leave focus on body, where a panel listener would hear nothing.
  useEffect(() => {
    if (!open) return;
    const onKeyDown = (event: KeyboardEvent) => {
      // Modal sits above every Drawer, and any dialog after this one in the document is above it.
      if (!isTopDialog(panel.current)) return;
      if (event.key === "Escape") {
        onClose();
        return;
      }
      if (event.key !== "Tab") return;
      const items = focusable(panel.current);
      const first = items[0];
      const last = items[items.length - 1];
      const active = document.activeElement;
      const lost = !panel.current?.contains(active);
      if (event.shiftKey && (lost || active === first || active === panel.current)) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && (lost || active === last)) {
        event.preventDefault();
        first.focus();
      }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [open, onClose]);
  if (!open) return null;
  return (
    // z-40 sits under Modal's z-50, so the step-up prompt opens above a drawer. The panel takes
    // no CSS transform: that would anchor a Modal opened inside it to the panel, not the viewport.
    // !mt-0, as on Modal: a `space-y-*` parent would give the overlay a top margin.
    <div className="fixed inset-0 z-40 !mt-0 flex justify-end bg-black/50" onClick={onClose}>
      <div
        ref={panel}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        tabIndex={-1}
        onClick={(e) => e.stopPropagation()}
        className={cx(
          "flex h-full w-full flex-col border-l border-border bg-card shadow-xl",
          width === "lg" ? "max-w-3xl" : "max-w-lg",
        )}
      >
        <div className="flex items-center justify-between gap-3 border-b border-border px-5 py-3">
          <h2 id={titleId} className="min-w-0 truncate text-lg font-semibold">{title}</h2>
          <Button variant="ghost" className="px-2" onClick={onClose} aria-label="Close">
            ✕
          </Button>
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto p-5">{children}</div>
      </div>
    </div>
  );
}
