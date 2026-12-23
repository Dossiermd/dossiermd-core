import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it } from "vitest";
import type { RecentError } from "@/lib/api";
import { RecentErrors } from "./RecentErrors";

const error: RecentError = {
  last_at: "2026-12-23T10:15:00Z",
  count: 3,
  version: "0.2.0",
  method: "GET",
  route: "/families/{family_id}/goal",
  status: 500,
  request_id: "r1",
  error: "builtins.ValueError",
  frames: ["app/services/x.py:12 in save"],
  extension: false,
};
const open = async (shown: RecentError) => {
  render(<RecentErrors errors={[shown]} />);
  await userEvent.click(screen.getByRole("button", { name: /^Report / }));
};

afterEach(cleanup);

it("shows the whole report, with what the person typed, before anything leaves", async () => {
  await open(error);
  await userEvent.type(screen.getByLabelText(/What was happening/), "Opened the diary");
  expect(screen.getAllByText("Opened the diary").some((node) => node.tagName === "DD")).toBe(true);
  expect(screen.getByText(/app\/services\/x\.py:12 in save/)).toBeTruthy();
  const link = screen.getByRole("link", { name: /Open a GitHub issue/ });
  expect(new URL(link.getAttribute("href") ?? "").searchParams.get("steps")).toBe("Opened the diary");
  expect(screen.getByRole("link", { name: "Report it privately" })).toBeTruthy();
});

it("keeps an open report when the list cannot be read again", async () => {
  const { rerender } = render(<RecentErrors errors={[error]} />);
  await userEvent.click(screen.getByRole("button", { name: /^Report / }));
  await userEvent.type(screen.getByLabelText(/What was happening/), "Typing");
  rerender(<RecentErrors errors={null} />);
  expect((screen.getByLabelText(/What was happening/) as HTMLTextAreaElement).value).toBe("Typing");
});

it("keeps an extension's error off the public repository", async () => {
  await open({ ...error, extension: true });
  expect(screen.queryByRole("link")).toBeNull();
  expect(screen.getByRole("button", { name: "Copy report" })).toBeTruthy();
});

it("never calls errors it could not read none", () => {
  render(<RecentErrors errors={null} />);
  expect(screen.getByText(/recent errors are unavailable/)).toBeTruthy();
  expect(screen.queryByText(/No server errors/)).toBeNull();
});
