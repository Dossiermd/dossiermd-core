import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { safeStorage } from "~/compat/safeStorage";
import { ThemeToggle } from "./ThemeToggle";
import { applyStoredTheme, applyTheme, nextTheme, readTheme } from "./theme";

const KEY = "dmd.viewer.theme";

beforeEach(() => {
  safeStorage.remove(KEY);
  localStorage.clear();
  document.documentElement.classList.remove("dark");
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

describe("the viewer theme", () => {
  it("defaults to following the system", () => {
    expect(readTheme()).toBe("auto");
  });

  it("paints an explicit choice onto the document", () => {
    expect(applyTheme("dark")).toBe("dark");
    expect(document.documentElement.classList.contains("dark")).toBe(true);
    expect(applyTheme("light")).toBe("light");
    expect(document.documentElement.classList.contains("dark")).toBe(false);
  });

  it("cycles auto → light → dark → auto", () => {
    expect(nextTheme("auto")).toBe("light");
    expect(nextTheme("light")).toBe("dark");
    expect(nextTheme("dark")).toBe("auto");
  });

  it("ignores a stored value it doesn't recognise", () => {
    safeStorage.set(KEY, "chartreuse");
    expect(readTheme()).toBe("auto");
    expect(applyStoredTheme()).toBe("auto");
  });

  it("remembers a choice made in the toggle, and forgets it again on auto", () => {
    render(<ThemeToggle />);
    fireEvent.click(screen.getByRole("button", { name: "Theme: follow the system" }));
    expect(readTheme()).toBe("light");
    expect(screen.getByRole("button", { name: "Theme: light" })).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Theme: light" }));
    expect(readTheme()).toBe("dark");
    expect(document.documentElement.classList.contains("dark")).toBe(true);

    fireEvent.click(screen.getByRole("button", { name: "Theme: dark" }));
    // Back to auto: nothing stored, so the next archive opened follows the OS again.
    expect(safeStorage.get(KEY)).toBeNull();
    expect(readTheme()).toBe("auto");
  });

  it("auto follows system changes without moving focus; explicit light ignores them", () => {
    let dark = false;
    const listeners = new Set<() => void>();
    vi.stubGlobal("matchMedia", () => ({ get matches() { return dark; },
      addEventListener: (_: string, listener: () => void) => listeners.add(listener),
      removeEventListener: (_: string, listener: () => void) => listeners.delete(listener),
    }));
    applyStoredTheme();
    render(<ThemeToggle />);
    const toggle = screen.getByRole("button", { name: "Theme: follow the system" });
    toggle.focus();
    act(() => { dark = true; listeners.forEach(listener => listener()); });
    expect(document.documentElement.classList.contains("dark")).toBe(true);
    expect(document.activeElement).toBe(toggle);
    fireEvent.click(toggle);
    expect(document.documentElement.classList.contains("dark")).toBe(false);
    act(() => listeners.forEach(listener => listener()));
    expect(document.documentElement.classList.contains("dark")).toBe(false);
    expect(document.activeElement).toBe(toggle);
  });

  it("denied storage still paints each explicit choice and retains keyboard focus", () => {
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => { throw new DOMException("Denied", "SecurityError"); });
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new DOMException("Denied", "SecurityError"); });
    vi.spyOn(Storage.prototype, "removeItem").mockImplementation(() => { throw new DOMException("Denied", "SecurityError"); });
    applyStoredTheme();
    render(<ThemeToggle />);
    const toggle = screen.getByRole("button", { name: "Theme: follow the system" });
    toggle.focus();
    fireEvent.click(toggle);
    expect(document.documentElement.classList.contains("dark")).toBe(false);
    fireEvent.click(toggle);
    expect(document.documentElement.classList.contains("dark")).toBe(true);
    expect(screen.getByRole("button", { name: "Theme: dark" })).toBe(toggle);
    expect(document.activeElement).toBe(toggle);
  });
});
