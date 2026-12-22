import { Suspense } from "react";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { ErrorBoundary, lazyPage } from "./ErrorBoundary";

afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

it("shows a page once its code has arrived", async () => {
  const Page = lazyPage(async () => ({ name }: { name: string }) => <p>Hello {name}</p>);
  render(<ErrorBoundary><Suspense fallback={<p>Loading</p>}><Page name="Alex" /></Suspense></ErrorBoundary>);
  expect(screen.getByText("Loading")).toBeTruthy();
  expect(await screen.findByText("Hello Alex")).toBeTruthy();
});

it("says a page's code didn't load, and Try again reloads", async () => {
  // What a tab left open across a release gets: the file its page names is gone.
  vi.spyOn(console, "error").mockImplementation(() => {});
  const reload = vi.fn();
  vi.stubGlobal("location", { ...window.location, reload });
  const Page = lazyPage<() => null>(() => Promise.reject(new TypeError("Failed to fetch dynamically imported module")));
  render(<ErrorBoundary><Suspense fallback={null}><Page /></Suspense></ErrorBoundary>);
  expect(await screen.findByRole("heading", { name: "This page couldn't load" })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(reload).toHaveBeenCalledOnce();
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
