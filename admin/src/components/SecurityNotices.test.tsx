// The operator's own durable security notices, labels only.
import "@testing-library/jest-dom/vitest";
import { afterEach, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { NOTICE_LABELS, SecurityNotices } from "./SecurityNotices";

const mocks = vi.hoisted(() => ({ securityNotices: vi.fn() }));
vi.mock("@/lib/api", () => ({
  api: { securityNotices: mocks.securityNotices },
  ApiError: class extends Error {},
}));
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

it("lists only fixed notice labels and times", async () => {
  mocks.securityNotices.mockResolvedValue([
    { id: "1", kind: "factor_reset", created_at: "2026-10-26T12:00:00Z" },
    { id: "2", kind: "signin", created_at: "2026-10-26T11:00:00Z" },
    { id: "3", kind: "unknown_future_kind", created_at: "2026-10-26T10:00:00Z" },
  ]);
  render(<SecurityNotices />);
  expect(await screen.findByText(NOTICE_LABELS.factor_reset)).toBeInTheDocument();
  expect(screen.getByText(NOTICE_LABELS.signin)).toBeInTheDocument();
  expect(screen.getByText("Security notice")).toBeInTheDocument();
  expect(mocks.securityNotices).toHaveBeenCalledTimes(1);
});

it("announces a load failure", async () => {
  mocks.securityNotices.mockRejectedValue(new Error("down"));
  render(<SecurityNotices />);
  expect(await screen.findByRole("alert")).toHaveTextContent("Couldn't load your security notices.");
});
