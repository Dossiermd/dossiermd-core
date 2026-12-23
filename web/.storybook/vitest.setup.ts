import { setProjectAnnotations } from "@storybook/react";
import { afterAll, vi } from "vitest";
import { settleToasts } from "../src/test/settleToasts";
import preview from "./preview";

// Registered first, so it runs last: after a file's own teardown, before jsdom goes.
afterAll(settleToasts);

// Real cookie coordinator with test-only browser primitives for jsdom API/provider suites.
// Realm/cross-tab suites explicitly unmock the wrapper and supply their own browser harness.
vi.mock("@/lib/browserSession", async () => {
  const { testBrowserSession } = await import("../src/lib/browserSession.apiTestSupport");
  return { browserSession: testBrowserSession, BROWSER_BOUNDARY_EVENT: "dm-browser-boundary", BROWSER_STATE_EVENT: "dm-browser-state" };
});

// Mock the api layer's MUTATION methods so form-submit interaction tests work in the network-less
// harness. A create/update/delete/… call resolves to a benign value — echoing the submitted body
// as the "created" entity (usually a valid-enough row for the mutation's onSuccess to run + re-render
// without crashing). QUERY methods (list/get/tree/search/me/…) are LEFT as the real implementation,
// which just rejects in the harness → the query stays in its guarded empty/loading state exactly as
// before, so no existing (query-only) story regresses. Only affects the story harnesses; the lib unit
// tests don't import the api.
vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  // `erase(?!Preview)` — `eraseFamily` (whole-family crypto-shred) is a write, but
  // `erasePreview` is a GET and must stay a real (rejecting) call like every other query method.
  const MUTATION_RE =
    /^(create|update|delete|save|add|remove|log|resolve|complete|revoke|accept|reject|close|import|send|mark|snooze|set|patch|generate|copy|start|book|invite|apply|rename|provision|regenerate|verify|register|enroll|disable|enable|upload|restore|reset|request|pair|link|unlink|share|store|finish|end|attend|claim|adopt|toggle|put|post|demo|erase(?!Preview))/i;
  const realApi = actual.api as Record<string, unknown>;
  // Every mutation call, in order, with the body that was SUBMITTED — published on the global so
  // an interaction test can assert what the page actually sent. The echo above answers any body
  // with a plausible entity, so a toast alone can't tell a complete payload from a lossy one,
  // and the (network-less) list refetch fails either way, so the DOM can't tell a fired mutation
  // from one that never happened.
  const calls: { method: string; body?: Record<string, unknown> }[] = [];
  (globalThis as unknown as { __storyMutations: typeof calls }).__storyMutations = calls;
  const mockApi = new Proxy(realApi, {
    get(target, prop) {
      const orig = target[prop as string];
      if (vi.isMockFunction(orig)) return orig;
      if (typeof orig === "function" && typeof prop === "string" && MUTATION_RE.test(prop)) {
        return async (...args: unknown[]) => {
          const body = args.find((a) => a && typeof a === "object" && !Array.isArray(a)) as
            | Record<string, unknown>
            | undefined;
          calls.push({ method: prop, body });
          return { id: "mock-id", ...(body ?? {}) };
        };
      }
      return orig;
    },
  });
  return { ...actual, api: mockApi };
});

// Register the Storybook preview (theme decorator + parameters) so composeStories() in the
// portable-stories tests renders each story exactly as Storybook does.
setProjectAnnotations([preview]);

// jsdom doesn't implement these browser APIs that real components (charts, Radix primitives,
// lazy images) reach for. Stub them so page/component stories render instead of throwing.
class ResizeObserverStub {
  observe() {}
  unobserve() {}
  disconnect() {}
}
class IntersectionObserverStub {
  observe() {}
  unobserve() {}
  disconnect() {}
  takeRecords() {
    return [];
  }
  root = null;
  rootMargin = "";
  thresholds = [];
}
globalThis.ResizeObserver ??= ResizeObserverStub as unknown as typeof ResizeObserver;
globalThis.IntersectionObserver ??=
  IntersectionObserverStub as unknown as typeof IntersectionObserver;
if (!window.matchMedia) {
  window.matchMedia = vi.fn().mockImplementation((query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    addListener: vi.fn(),
    removeListener: vi.fn(),
    dispatchEvent: vi.fn(),
  }));
}
if (!Element.prototype.scrollIntoView) {
  Element.prototype.scrollIntoView = vi.fn();
}
if (!Element.prototype.scrollBy) {
  Element.prototype.scrollBy = vi.fn();
}
// Pointer capture: sonner's swipe-to-dismiss calls setPointerCapture from its pointerdown
// handler, so ANY click inside a toast throws in jsdom — an unhandled error that fails the whole
// run, not just the story. `setPointerCapture` is the only one anything installed here calls
// (sonner/dist/index.mjs; no @radix-ui package references pointer capture); the other two are
// the rest of the jsdom trio, stubbed for symmetry so a partial API can't surprise us later.
if (!Element.prototype.setPointerCapture) {
  Element.prototype.setPointerCapture = vi.fn();
}
if (!Element.prototype.releasePointerCapture) {
  Element.prototype.releasePointerCapture = vi.fn();
}
if (!Element.prototype.hasPointerCapture) {
  Element.prototype.hasPointerCapture = vi.fn(() => false);
}
// Vitest 5.0's jsdom URL shim converts a jsdom Blob by reading a private impl symbol that jsdom 30
// no longer exposes, so every unmocked URL.createObjectURL(blob) throws ("reading '_buffer'") —
// which failed DocumentPreview's load inside the DocumentReadingSurface story. jsdom can't load a
// blob: URL anyway, so a test only needs a unique string; vi.spyOn mocks still layer on top.
let objectUrlCount = 0;
URL.createObjectURL = () => `blob:jsdom/${++objectUrlCount}`;
URL.revokeObjectURL = () => {};
// jsdom draws nothing by itself, but it picks up the native canvas package that pdfjs-dist installs
// for Node. Keep these suites without a canvas, whatever happens to be installed.
HTMLCanvasElement.prototype.getContext = () => null;
