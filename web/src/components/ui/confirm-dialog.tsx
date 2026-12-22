import { TriangleAlert } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Spinner } from "@/components/ui/feedback";
import { FormError } from "@/components/ui/form-error";

/**
 * A styled confirmation modal — a drop-in replacement for the browser's
 * `window.confirm`. Controlled via `open`/`onOpenChange`; call `onConfirm` to act.
 * `children` render between the header and the buttons, for content that can't live inside
 * the description (a `<p>`), such as checkboxes that refine what the confirm does.
 * It can't be dismissed while `loading`, so a failure always has somewhere to land: pass it as
 * `error` and keep the dialog open until `onConfirm`'s action succeeds.
 */
export function ConfirmDialog({
  open,
  onOpenChange,
  title,
  description,
  confirmLabel = "Confirm",
  cancelLabel = "Cancel",
  destructive = false,
  loading = false,
  confirmDisabled = false,
  error,
  onConfirm,
  children,
  contentClassName,
  overlayClassName,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  description?: React.ReactNode;
  confirmLabel?: string;
  cancelLabel?: string;
  destructive?: boolean;
  loading?: boolean;
  confirmDisabled?: boolean;
  error?: string | null;
  onConfirm: () => void;
  children?: React.ReactNode;
  contentClassName?: string;
  overlayClassName?: string;
}) {
  return (
    <Dialog open={open} onOpenChange={(next) => (next || !loading) && onOpenChange(next)}>
      <DialogContent className={`sm:max-w-md ${contentClassName ?? ""}`} overlayClassName={overlayClassName}>
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            {destructive && <TriangleAlert className="size-5 text-destructive" />}
            {title}
          </DialogTitle>
          {description && <DialogDescription>{description}</DialogDescription>}
        </DialogHeader>
        {children}
        <FormError message={error} />
        <div className="mt-4 flex justify-end gap-2">
          <Button variant="outline" onClick={() => onOpenChange(false)} disabled={loading}>
            {cancelLabel}
          </Button>
          <Button
            variant={destructive ? "destructive" : "default"}
            onClick={onConfirm}
            disabled={loading || confirmDisabled}
          >
            {loading && <Spinner className="size-4" />}
            {confirmLabel}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
