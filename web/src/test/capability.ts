import { vi } from "vitest";
import { bootstrapCapability, dropCapability, type OpenPost } from "@/bootstrap/capability";

/** The fixture handle a landing test's open returns; never a real authority. */
export const TEST_HANDLE = "handle-sentinel";

/** Land on a mailed-link URL exactly as the module entry does: capture, clear history (an
 *  injected `replace`) and start the one open through `post` (a successful open by default).
 *  Returns the tokenless path to mount the router at. Call `dropCapability()` after each test. */
export function landOn(url: string, post?: OpenPost) {
  const parsed = new URL(url, "https://app.test");
  const open = vi.fn<OpenPost>(post ?? (async () => ({
    handle: TEST_HANDLE,
    expires_at: new Date(Date.now() + 600_000).toISOString(),
  })));
  const replace = vi.fn();
  const owner = bootstrapCapability(
    { pathname: parsed.pathname, search: parsed.search, hash: parsed.hash },
    replace,
    open,
  );
  const cleanPath: string = replace.mock.calls[0]?.[2] ?? parsed.pathname;
  return { cleanPath, open, owner, replace };
}

/** `landOn`, then wait for the one open to settle, so the page renders its ready state. */
export async function landReady(url: string, post?: OpenPost) {
  const landed = landOn(url, post);
  await landed.owner?.open();
  return landed;
}

export { dropCapability };
