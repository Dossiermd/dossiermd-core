import { afterEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { ApiError, NetworkError } from "@/lib/api";
import { ReadSection } from "./ReadSection";

afterEach(cleanup);
const id = "c2959ed8-d071-45dd-970b-ad3570aeeae6";
const error = new ApiError(500, "PRIVATE NOTE", undefined, true, id);
const at = 1792152000000; // 2026-10-16T12:00:00Z
const children = (values: number[] | null) => <p>{values === null ? "Known null" : values.length ? values.join(", ") : "No readings"}</p>;
const props = { subject: "your readings", onRetry: vi.fn(), pending: <p>Pending read</p>, children };

it("keeps rows and one announced server error through a checking rerender", () => {
  const onRetry = vi.fn();
  const view = render(<ReadSection {...props} onRetry={onRetry} query={{ data: [136], isError: true, error, isFetching: false, dataUpdatedAt: at }} />);
  expect(screen.getByText("136")).toBeTruthy();
  const alert = screen.getByRole("alert");
  expect(alert.textContent).toContain("Couldn't refresh your readings. Showing the last information that loaded.");
  expect(alert.textContent).toContain("DossierMD couldn't load this information. Try again.");
  const reference = screen.getByText(`Reference: ${id}`);
  expect(alert.contains(reference)).toBe(false);
  expect(screen.queryByText(/PRIVATE NOTE/)).toBeNull();
  const retry = screen.getByRole("button", { name: "Retry" });
  expect(alert.contains(retry)).toBe(false);
  expect(document.getElementById(retry.getAttribute("aria-describedby") ?? "")).toBe(alert);
  fireEvent.click(retry);
  expect(onRetry).toHaveBeenCalledTimes(1);
  expect(onRetry).toHaveBeenCalledWith();
  view.rerender(<ReadSection {...props} onRetry={onRetry} query={{ data: [136], isError: true, error, isFetching: true, dataUpdatedAt: at }} />);
  expect(screen.getByRole("alert")).toBe(alert);
  expect((screen.getByRole("button", { name: "Checking…" }) as HTMLButtonElement).disabled).toBe(true);
  expect(screen.getByText("136")).toBeTruthy();
});

it("announces again only after an explicit retry settles as failed", () => {
  const query = { data: [136], isError: true, error, isFetching: false };
  const view = render(<ReadSection {...props} query={query} />);
  const alert = screen.getByRole("alert");
  const message = alert.firstChild;
  view.rerender(<ReadSection {...props} query={{ ...query, error: new ApiError(500, "PRIVATE NOTE", undefined, true, "d2959ed8-d071-45dd-970b-ad3570aeeae6"), isFetching: true }} />);
  view.rerender(<ReadSection {...props} query={query} />);
  expect(alert.firstChild).toBe(message); // an automatic poll never repeats the alert
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  view.rerender(<ReadSection {...props} query={{ ...query, isFetching: true }} />);
  expect(alert.firstChild).toBe(message);
  view.rerender(<ReadSection {...props} query={query} />);
  expect(screen.getByRole("alert")).toBe(alert);
  expect(alert.firstChild).not.toBe(message); // new settled attempt, even with identical copy
  view.rerender(<ReadSection {...props} query={{ data: [140], isError: false, isFetching: false }} />);
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.getByText("140")).toBeTruthy();
});

it("never renders empty children on first failure, including while Retry checks", () => {
  const query = { data: undefined, isError: true, error };
  const view = render(<ReadSection {...props} query={query} />);
  expect(screen.getByRole("alert").textContent).toContain("We can't tell you about your readings yet — this didn't load. Nothing has been lost.");
  expect(screen.queryByText("No readings")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  // TanStack resets an initial failed query to pending while it refetches.
  view.rerender(<ReadSection {...props} query={{ data: undefined, isError: false, isFetching: true }} />);
  expect(screen.getByRole("alert")).toBeTruthy();
  expect(screen.queryByText("No readings")).toBeNull();
  view.rerender(<ReadSection {...props} query={{ data: [], isError: false, dataUpdatedAt: at }} />);
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.getByText("No readings")).toBeTruthy();
});

it.each([[], null])("marks retained %j as stale without inventing a timestamp", (data) => {
  render(<ReadSection {...props} query={{ data, isError: true, error: new NetworkError() }} />);
  expect(screen.getByRole("alert").textContent).toContain("Showing the last information that loaded.");
  expect(screen.getByText(data === null ? "Known null" : "No readings")).toBeTruthy();
  expect(screen.queryByText(/Reference:|Last loaded/)).toBeNull();
});

it.each([403, 404])("hides stale rows after a JSON %i, including during a retry", (status) => {
  const query = { data: [136], isError: true, error: new ApiError(status, "PRIVATE NOTE", undefined, true, id) };
  const view = render(<ReadSection {...props} query={query} />);
  expect(screen.queryByText("136")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  view.rerender(<ReadSection {...props} query={{ data: [136], isError: false, isFetching: true }} />);
  expect(screen.queryByText("136")).toBeNull();
});

// Twins: Android RetainedReadTest ↔ iOS RetainedReadTests/PollDecisionTests.
it.each([401, 403, 404, 410])("keeps JSON %i revocation latched through failed retries until live recovery", (status) => {
  const baseline = { data: [136], isError: false, isFetching: false, dataUpdatedAt: at };
  const view = render(<ReadSection {...props} query={baseline} />);
  expect(screen.getByText("136")).toBeTruthy();
  view.rerender(<ReadSection {...props} query={{ ...baseline, isError: true, error: new ApiError(status, "PRIVATE NOTE", undefined, true, id) }} />);
  expect(screen.queryByText("136")).toBeNull();
  for (const failedRetry of [error, new NetworkError(), new SyntaxError("PRIVATE NOTE")]) {
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    view.rerender(<ReadSection {...props} query={{ ...baseline, isFetching: true }} />);
    expect(screen.queryByText("136")).toBeNull();
    view.rerender(<ReadSection {...props} query={{ ...baseline, isError: true, error: failedRetry }} />);
    expect(screen.queryByText("136")).toBeNull();
    expect(screen.queryByText(/Last loaded/)).toBeNull();
    expect(screen.getByRole("alert").textContent).toContain("We can't tell you about your readings yet");
  }
  view.rerender(<ReadSection {...props} query={{ ...baseline, data: [140], dataUpdatedAt: at + 2000 }} />);
  expect(screen.getByText("140")).toBeTruthy();
  expect(screen.queryByRole("alert")).toBeNull();
  view.rerender(<ReadSection {...props} query={{ ...baseline, data: [140], isError: true, error, dataUpdatedAt: at + 2000 }} />);
  expect(screen.getByText("140")).toBeTruthy();
});

it("resets notice and content when its owner remounts", () => {
  const view = render(<ReadSection key="old-session" {...props} query={{ data: [136], isError: true, error }} />);
  view.rerender(<ReadSection key="same-user-new-session" {...props} query={{ data: undefined, isError: false }} />);
  expect(screen.queryByText("136")).toBeNull();
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.getByText("Pending read")).toBeTruthy();
});

it("keeps the settled failure when a retry is paused without a live success", () => {
  const view = render(<ReadSection {...props} query={{ data: undefined, isError: true, error }} />);
  view.rerender(<ReadSection {...props} query={{ data: undefined, isError: false, isFetching: false }} />);
  expect(screen.getByRole("alert")).toBeTruthy();
  expect(screen.queryByText("No readings")).toBeNull();
});
