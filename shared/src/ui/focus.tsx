import { createContext, useContext, useRef, type ReactNode, type RefObject } from "react";

export type FocusRef = RefObject<HTMLElement | null>;

export type DialogFocusOptions = {
  returnFocusRef?: FocusRef;
  fallbackFocusRef?: FocusRef;
};

type FocusScope = DialogFocusOptions & {
  onReturnFocus?: () => void;
  active: RefObject<DialogFocusOwner | null>;
};

// Sibling confirmations temporarily own the scope while their editor remains mounted.
export type DialogFocusOwner = {
  mounted: boolean;
  /** The dialog on screen: where focus goes when a confirmation over it closes and its opener is
   *  gone or disabled (a Save that locked its form), never the page behind. */
  content: HTMLElement | null;
  previous: DialogFocusOwner | null;
};

const DialogFocusContext = createContext<FocusScope | null>(null);

export function DialogFocusScope({ children, ...options }: DialogFocusOptions & {
  onReturnFocus?: () => void;
  children: ReactNode;
}) {
  const active = useRef<DialogFocusOwner | null>(null);
  return <DialogFocusContext.Provider value={{ ...options, active }}>{children}</DialogFocusContext.Provider>;
}

export function useDialogFocusScope() {
  return useContext(DialogFocusContext);
}

/** Availability only; a focus attempt must still verify that the target accepted it. */
export function isFocusTargetAvailable(target: HTMLElement | null | undefined): target is HTMLElement {
  if (!target?.isConnected || target === target.ownerDocument.body || target === target.ownerDocument.documentElement) return false;
  if (target.matches(":disabled") || target.closest("[hidden], [inert]")) return false;
  const view = target.ownerDocument.defaultView;
  for (let element: HTMLElement | null = target; element; element = element.parentElement) {
    const style = view?.getComputedStyle(element);
    if (style?.display === "none" || style?.visibility === "hidden" || style?.visibility === "collapse") return false;
  }
  return true;
}

/** Restore without scrolling, accepting only a usable target that actually took focus. */
export function focusFirstAvailable(targets: readonly (HTMLElement | null | undefined)[]): HTMLElement | null {
  for (const target of targets) {
    if (!isFocusTargetAvailable(target)) continue;
    target.focus({ preventScroll: true });
    if (target.ownerDocument.activeElement === target) return target;
  }
  return null;
}
