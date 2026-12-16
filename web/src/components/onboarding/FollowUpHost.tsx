import { useLayoutEffect, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";

/** Keeps a follow-up step mounted at the wizard level while its DOM shows inside the dialog.
 *
 *  The five base steps put their form ABOVE the dialog so that closing the dialog (the "Leave"
 *  answer to an unconfirmed save) cannot discard a frozen save body or its idempotency key. The
 *  follow-up steps are plain components that use the same hooks (`useFormWrite`,
 *  `useReportWritePending`); rendering them inside `DialogContent` would unmount them with it.
 *  Here the children render into ONE stable detached element through a portal, and that element
 *  is moved into `container` (a slot inside the dialog body) whenever there is one. A portal
 *  into a changing container would remount the children, so the container never changes. */
export function FollowUpHost({ container, children }: { container: HTMLElement | null; children: ReactNode }) {
  const [host] = useState(() => {
    const el = document.createElement("div");
    el.className = "w-full";
    return el;
  });
  useLayoutEffect(() => {
    if (!container) return;
    container.appendChild(host);
    return () => { host.remove(); };
  }, [container, host]);
  return createPortal(children, host);
}
