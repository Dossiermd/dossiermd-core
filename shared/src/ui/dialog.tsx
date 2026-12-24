import * as DialogPrimitive from "@radix-ui/react-dialog";
import { X } from "lucide-react";
import {
  createContext, forwardRef, useCallback, useContext, useLayoutEffect, useRef, useState,
  type ComponentPropsWithoutRef, type ElementRef,
} from "react";
import { cn } from "../lib/cn";
import { focusFirstAvailable, useDialogFocusScope, type DialogFocusOptions, type DialogFocusOwner } from "./focus";

type DialogFocus = DialogFocusOptions & {
  modal: boolean;
  trigger: React.RefObject<HTMLButtonElement | null>;
  active: React.RefObject<DialogFocusOwner | null>;
  parent: DialogFocus | null;
  scope: ReturnType<typeof useDialogFocusScope>;
};
const DialogFocusContext = createContext<DialogFocus | null>(null);

export function Dialog({ returnFocusRef, fallbackFocusRef, modal = true, ...props }:
  ComponentPropsWithoutRef<typeof DialogPrimitive.Root> & DialogFocusOptions) {
  const parent = useContext(DialogFocusContext);
  const inherited = useDialogFocusScope();
  // A child dialog returns locally inside its parent, without retiring the page's launch.
  const scope = parent ? null : inherited;
  const trigger = useRef<HTMLButtonElement | null>(null);
  const active = useRef<DialogFocusOwner | null>(null);
  return <DialogFocusContext.Provider value={{
    trigger, active, parent, scope, modal,
    returnFocusRef, fallbackFocusRef,
  }}><DialogPrimitive.Root {...props} modal={modal} /></DialogFocusContext.Provider>;
}

export const DialogTrigger = forwardRef<
  ElementRef<typeof DialogPrimitive.Trigger>,
  ComponentPropsWithoutRef<typeof DialogPrimitive.Trigger>
>((props, ref) => {
  const trigger = useContext(DialogFocusContext)?.trigger;
  const composedRef = useCallback((node: HTMLButtonElement | null) => {
    if (trigger) trigger.current = node;
    const cleanup: unknown = typeof ref === "function" ? ref(node) : undefined;
    if (ref && typeof ref !== "function") ref.current = node;
    return () => {
      if (trigger) trigger.current = null;
      if (typeof cleanup === "function") cleanup();
      else if (typeof ref === "function") ref(null);
      else if (ref) ref.current = null;
    };
  }, [ref, trigger]);
  return <DialogPrimitive.Trigger {...props} ref={composedRef} />;
});
DialogTrigger.displayName = "DialogTrigger";
export const DialogClose = DialogPrimitive.Close;

type DialogContentProps = ComponentPropsWithoutRef<typeof DialogPrimitive.Content> & DialogFocusOptions & {
  /** Override the backdrop — e.g. an opaque `bg-background` so the app behind is fully
   *  hidden (used by the onboarding wizard) instead of the default dimmed overlay. */
  overlayClassName?: string;
  /** Shown-once secrets require an explicit acknowledgement button. */
  hideClose?: boolean;
  /** A save is in flight: the built-in Close is disabled, and looks it. Escape still reaches
   *  `onOpenChange`, so a slow save never traps the keyboard. */
  busy?: boolean;
};

export const DialogContent = forwardRef<ElementRef<typeof DialogPrimitive.Content>, DialogContentProps>(
  ({ overlayClassName, ...props }, ref) => (
    <DialogPrimitive.Portal>
      <DialogPrimitive.Overlay
        className={cn(
          "fixed inset-0 z-50 bg-black/50 backdrop-blur-sm data-[state=open]:animate-fade-in",
          overlayClassName,
        )}
      />
      <DialogSurface {...props} ref={ref} />
    </DialogPrimitive.Portal>
  ),
);
DialogContent.displayName = "DialogContent";

// Mount inside the portal, once per opening, before even a React autoFocus child can
// take focus. Radix does not emit open-autofocus when that child already has focus.
const DialogSurface = forwardRef<ElementRef<typeof DialogPrimitive.Content>, DialogContentProps>(
  ({ className, children, hideClose = false, busy = false, returnFocusRef, fallbackFocusRef,
    onOpenAutoFocus, onCloseAutoFocus, onInteractOutside, ...props }, ref) => {
    const owner = useContext(DialogFocusContext);
    const [saved] = useState(() => ({
      token: { mounted: false, content: null, previous: null } as DialogFocusOwner,
      opener: document.activeElement as HTMLElement | null, registered: false, returned: false, interactedOutside: false,
    }));
    const contentRef = useCallback((node: ElementRef<typeof DialogPrimitive.Content> | null) => {
      saved.token.content = node;
      if (typeof ref === "function") return ref(node);
      if (ref) ref.current = node;
    }, [ref, saved]);
    const active = owner?.active;
    const scopeActive = owner?.scope?.active;
    useLayoutEffect(() => {
      // StrictMode replays setup: capture the predecessor only on the first registration.
      if (!saved.registered) {
        saved.token.previous = scopeActive?.current ?? null;
        saved.registered = true;
      }
      saved.token.mounted = true;
      if (active) active.current = saved.token;
      if (scopeActive) scopeActive.current = saved.token;
      return () => { saved.token.mounted = false; };
    }, [active, scopeActive, saved]);
    return (
      <DialogPrimitive.Content
        ref={contentRef}
        className={cn(
          "fixed left-1/2 top-1/2 z-50 grid grid-cols-[minmax(0,1fr)] max-h-[90dvh] w-[calc(100%-2rem)] max-w-lg -translate-x-1/2 -translate-y-1/2 gap-4 overflow-auto overscroll-contain rounded-2xl border border-border bg-card p-6 shadow-xl data-[state=open]:animate-slide-up",
          className,
        )}
        {...props}
        onOpenAutoFocus={onOpenAutoFocus}
        onInteractOutside={event => {
          onInteractOutside?.(event);
          if (owner?.modal === false && !event.defaultPrevented) saved.interactedOutside = true;
        }}
        onCloseAutoFocus={event => {
          // Radix dispatches this after teardown. Its StrictMode effect cleanup can also
          // dispatch while still mounted; that is not a completed close.
          if ((event.target as HTMLElement).isConnected) { event.preventDefault(); return; }
          onCloseAutoFocus?.(event);
          const prevented = event.defaultPrevented;
          event.preventDefault();
          if (saved.returned || (owner && owner.active.current !== saved.token)
            || (owner?.scope && owner.scope.active.current !== saved.token)) return;
          saved.returned = true;
          let previous = saved.token.previous;
          while (previous && !previous.mounted) previous = previous.previous;
          if (scopeActive) scopeActive.current = previous;
          if (prevented) return;
          // A sibling confirmation returns locally; only the final close retires the launch.
          const scope = previous ? null : owner?.scope;
          // Match Radix non-modal behavior: outside interaction owns the new focus.
          if (saved.interactedOutside) { scope?.onReturnFocus?.(); return; }
          const target = focusFirstAvailable([
            (returnFocusRef ?? owner?.returnFocusRef ?? scope?.returnFocusRef)?.current,
            owner?.trigger.current,
            saved.opener,
            (fallbackFocusRef ?? owner?.fallbackFocusRef ?? scope?.fallbackFocusRef)?.current,
            (previous ?? owner?.parent?.active.current)?.content,
          ]);
          if (target) scope?.onReturnFocus?.();
        }}
      >
        {children}
        {!hideClose && (
          <DialogPrimitive.Close
            aria-label="Close"
            disabled={busy}
            className="absolute right-4 top-4 inline-flex size-11 min-h-[44px] min-w-[44px] items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-accent hover:text-foreground disabled:pointer-events-none disabled:opacity-50"
          >
            <X className="size-4" />
          </DialogPrimitive.Close>
        )}
      </DialogPrimitive.Content>
    );
});
DialogSurface.displayName = "DialogSurface";

export function DialogHeader({ className, ...props }: React.HTMLAttributes<HTMLDivElement>) {
  // `max(3rem, 48px)` reserves the absolutely-positioned close button's width. Without it a title long
  // enough to wrap runs underneath the X — which is what a long questionnaire name did on a
  // 390px viewport. Every dialog benefits, so it belongs
  // on the primitive rather than at one call site.
  return <div className={cn("space-y-1 pr-[max(3rem,48px)]", className)} {...props} />;
}
export const DialogTitle = forwardRef<
  ElementRef<typeof DialogPrimitive.Title>,
  ComponentPropsWithoutRef<typeof DialogPrimitive.Title>
>(({ className, ...props }, ref) => (
  <DialogPrimitive.Title
    ref={ref}
    className={cn("font-serif text-xl font-medium", className)}
    {...props}
  />
));
DialogTitle.displayName = "DialogTitle";
export const DialogDescription = forwardRef<
  ElementRef<typeof DialogPrimitive.Description>,
  ComponentPropsWithoutRef<typeof DialogPrimitive.Description>
>(({ className, ...props }, ref) => (
  <DialogPrimitive.Description
    ref={ref}
    className={cn("text-sm text-muted-foreground", className)}
    {...props}
  />
));
DialogDescription.displayName = "DialogDescription";
