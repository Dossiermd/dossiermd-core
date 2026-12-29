import { useSyncExternalStore } from "react";

// Radix mounts every dialog directly under <body>, whichever card or menu opened it.
const isOpen = () => document.querySelector('[role="dialog"], [role="alertdialog"]') !== null;
function subscribe(changed: () => void) {
  const observer = new MutationObserver(changed);
  observer.observe(document.body, { childList: true });
  return () => observer.disconnect();
}

/** Whether any dialog is open, so a page can hold a live refresh that could unmount it with what
 *  was typed in it, or with a link that is shown only once. */
export const useDialogOpen = () => useSyncExternalStore(subscribe, isOpen);
