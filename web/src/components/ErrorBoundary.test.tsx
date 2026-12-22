import { Suspense, type ReactNode } from "react";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { ErrorBoundary, lazyPage } from "./ErrorBoundary";

afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

it("shows a page once its code has arrived", async () => {
  const Page = lazyPage(async () => ({ name }: { name: string }) => <p>Hello {name}</p>);
  render(<ErrorBoundary><Suspense fallback={<p>Loading</p>}><Page name="Alex" /></Suspense></ErrorBoundary>);
  expect(screen.getByText("Loading")).toBeTruthy();
  expect(await screen.findByText("Hello Alex")).toBeTruthy();
});

const failsOnce = () => {
  vi.spyOn(console, "error").mockImplementation(() => {});
  const load = vi.fn(async () => () => <p>Labs</p>).mockRejectedValueOnce(new TypeError("Failed to fetch dynamically imported module"));
  return { load, Page: lazyPage(load) };
};
const shown = (page: ReactNode) => <ErrorBoundary><Suspense fallback={null}>{page}</Suspense></ErrorBoundary>;

it("says a page's code didn't load, and Try again fetches it in place", async () => {
  const { load, Page } = failsOnce();
  render(shown(<Page />));
  expect(await screen.findByRole("heading", { name: "This page couldn't load" })).toBeTruthy();
  expect(load).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findByText("Labs")).toBeTruthy();
});

it("fetches a page again when it is opened again after a failure", async () => {
  const { Page } = failsOnce();
  render(shown(<Page />));
  await screen.findByRole("heading", { name: "This page couldn't load" });
  cleanup(); // Navigating away unmounts the boundary, which is keyed by route.
  render(shown(<Page />));
  expect(await screen.findByText("Labs")).toBeTruthy();
});

it.each([[true, 1], [false, 0]])("reloads after a second failure only while online (online: %s)", async (online, reloads) => {
  // Online, the file is gone because a new release replaced it.
  vi.spyOn(console, "error").mockImplementation(() => {});
  vi.spyOn(navigator, "onLine", "get").mockReturnValue(online);
  const reload = vi.fn();
  vi.stubGlobal("location", { ...window.location, reload });
  const load = vi.fn(() => Promise.reject<() => null>(new TypeError("Failed to fetch dynamically imported module")));
  const Page = lazyPage(load);
  render(shown(<Page />));
  for (const attempts of [1, 2]) {
    await waitFor(() => expect(load).toHaveBeenCalledTimes(attempts));
    fireEvent.click(await screen.findByRole("button", { name: "Try again" }));
  }
  expect(reload).toHaveBeenCalledTimes(reloads);
});

it("keeps a page's own crash recoverable without a reload", () => {
  vi.spyOn(console, "error").mockImplementation(() => {});
  let broken = true;
  const Page = () => { if (broken) throw new Error("bug"); return <p>Back</p>; };
  render(<ErrorBoundary><Page /></ErrorBoundary>);
  expect(screen.getByRole("heading", { name: "Something went wrong on this page" })).toBeTruthy();
  broken = false;
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(screen.getByText("Back")).toBeTruthy();
});
