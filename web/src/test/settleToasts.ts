import { toast } from "sonner";

// Taken before a test can install fake timers.
const realSetTimeout = globalThis.setTimeout;

/**
 * Wait for closed toasts to finish leaving. Sonner removes a closed toast on a 200 ms timer it
 * doesn't cancel on unmount, so a test file that ended sooner had it fire after jsdom was gone:
 * "window is not defined", in a run where every test passed.
 */
export async function settleToasts(): Promise<void> {
  if (toast.getHistory().length === 0) return;
  await new Promise((resolve) => realSetTimeout(resolve, 250));
}
