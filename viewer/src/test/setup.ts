/**
 * Browser APIs jsdom doesn't implement but the app's real components reach for.
 *
 * The viewer renders web's own chart and tree components unmodified — which is the point —
 * so it inherits their dependence on `ResizeObserver` (the chart measures its container) and
 * `matchMedia` (the theme). Stubbing them here, once, is what lets a section test render a
 * REAL page instead of a hand-made stand-in. Mirrors `web/.storybook/vitest.setup.ts`.
 */
import { vi } from "vitest";

class ResizeObserverStub {
  observe() {}
  unobserve() {}
  disconnect() {}
}

globalThis.ResizeObserver ??= ResizeObserverStub as unknown as typeof ResizeObserver;

// Route focus (web's RouteFocus, which the shell uses) reveals the heading it focuses.
if (!Element.prototype.scrollIntoView) {
  Element.prototype.scrollIntoView = vi.fn();
}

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
