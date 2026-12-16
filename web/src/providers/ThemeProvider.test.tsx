import { readFileSync } from "node:fs";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ThemeProvider, useTheme } from "./ThemeProvider";
import { UnitProvider, useUnit } from "./UnitProvider";
import { AuthContext } from "./AuthProvider";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

let systemDark = false;
let systemChange: (() => void) | undefined;

beforeEach(() => {
  localStorage.clear();
  document.documentElement.className = "";
  document.documentElement.removeAttribute("data-accent");
  systemDark = false;
  systemChange = undefined;
  vi.stubGlobal("matchMedia", () => ({
    matches: systemDark,
    addEventListener: (_event: string, listener: () => void) => { systemChange = listener; },
    removeEventListener: () => { systemChange = undefined; },
  }));
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  localStorage.clear();
  document.documentElement.className = "";
  document.documentElement.removeAttribute("data-accent");
});

function AppearanceControls() {
  const { resolved, setTheme, highContrast, setHighContrast, setAccent } = useTheme();
  return <>
    <output>{resolved}</output>
    <button onClick={() => setTheme("dark")}>Dark</button>
    <button onClick={() => setTheme("light")}>Light</button>
    <button onClick={() => setHighContrast(!highContrast)}>High contrast</button>
    <button onClick={() => setAccent("violet")}>Violet</button>
  </>;
}

it.each(["getter", "write"])("keeps the signed-out recovery surface mountable when storage blocks %s", (failure) => {
  function RecoverySurface() {
    const { activeUnit } = useUnit();
    return <><AppearanceControls /><p>{activeUnit ? "record" : "storage recovery guidance"}</p></>;
  }
  const blocked = () => { throw new DOMException("Blocked", "SecurityError"); };
  const spy = failure === "getter" ? vi.spyOn(window, "localStorage", "get").mockImplementation(blocked) :
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(blocked);
  try {
    render(<QueryClientProvider client={new QueryClient()}><ThemeProvider>
      <AuthContext.Provider value={{ user: null, loading: false, sessionUnverified: false,
        login: async () => null, completeTwofa: async () => {}, loginWithPasskey: async () => {},
        logout: () => {}, refreshUser: async () => {} }}>
        <UnitProvider><RecoverySurface /></UnitProvider>
      </AuthContext.Provider>
    </ThemeProvider></QueryClientProvider>);
    expect(screen.getByText("storage recovery guidance")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Dark" }));
    expect(screen.getByRole("status").textContent).toBe("dark");
  } finally { cleanup(); spy.mockRestore(); }
});

const combinations = [
  { dark: false, highContrast: false }, { dark: true, highContrast: false },
  { dark: false, highContrast: true }, { dark: true, highContrast: true },
];

it.each(combinations)("restores appearance before paint and on mounting: %j", ({ dark, highContrast }) => {
  localStorage.setItem("mm-theme", dark ? "dark" : "light");
  localStorage.setItem("mm-high-contrast", highContrast ? "1" : "0");
  localStorage.setItem("mm-accent", "violet");
  const html = readFileSync("index.html", "utf8");
  const script = html.match(/<script>([\s\S]*?)<\/script>/)![1];
  new Function("document", "localStorage", "window", script)(document, localStorage, window);
  expect(document.documentElement.classList.contains("dark")).toBe(dark);
  expect(document.documentElement.classList.contains("high-contrast")).toBe(highContrast);
  expect(document.documentElement.dataset.accent).toBe("violet");
  render(<ThemeProvider><AppearanceControls /></ThemeProvider>);
  expect(screen.getByRole("status").textContent).toBe(dark ? "dark" : "light");
  expect(document.documentElement.classList.contains("dark")).toBe(dark);
  expect(document.documentElement.classList.contains("high-contrast")).toBe(highContrast);
});

it.each([true, false])("keeps mode and contrast independent in either toggle order (contrast first: %s)", (contrastFirst) => {
  render(<ThemeProvider><AppearanceControls /></ThemeProvider>);
  for (const name of contrastFirst ? ["High contrast", "Dark"] : ["Dark", "High contrast"]) {
    fireEvent.click(screen.getByRole("button", { name }));
  }
  fireEvent.click(screen.getByRole("button", { name: "Violet" }));
  expect(document.documentElement.classList.contains("dark")).toBe(true);
  expect(document.documentElement.classList.contains("high-contrast")).toBe(true);
  expect(localStorage.getItem("mm-theme")).toBe("dark");
  expect(localStorage.getItem("mm-high-contrast")).toBe("1");
  expect(localStorage.getItem("mm-accent")).toBe("violet");
  fireEvent.click(screen.getByRole("button", { name: "Light" }));
  expect(document.documentElement.classList.contains("dark")).toBe(false);
  expect(document.documentElement.classList.contains("high-contrast")).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: "High contrast" }));
  expect(localStorage.getItem("mm-high-contrast")).toBe("0");
});

it("keeps high contrast when the system theme changes", () => {
  localStorage.setItem("mm-high-contrast", "1");
  render(<ThemeProvider><AppearanceControls /></ThemeProvider>);
  systemDark = true;
  act(() => systemChange?.());
  expect(screen.getByRole("status").textContent).toBe("dark");
  expect(document.documentElement.classList.contains("high-contrast")).toBe(true);
  systemDark = false;
  act(() => systemChange?.());
  expect(screen.getByRole("status").textContent).toBe("light");
  expect(document.documentElement.classList.contains("high-contrast")).toBe(true);
});
