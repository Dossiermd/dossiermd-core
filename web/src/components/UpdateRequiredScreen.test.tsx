import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { UpdateRequiredScreen } from "./UpdateRequiredScreen";
import {
  UPDATE_REQUIRED_BODY_WEB, UPDATE_REQUIRED_CHECK_AGAIN, UPDATE_REQUIRED_CHECK_FAILED, UPDATE_REQUIRED_KEPT_NOTE,
  UPDATE_REQUIRED_RELOAD, UPDATE_REQUIRED_STILL, UPDATE_REQUIRED_TITLE,
} from "@/lib/clientSignal";
import { clearUpgradeRequired, markUpgradeRequired, upgradeRequired } from "@/lib/clientUpgrade";
import { useUpgradeRequired } from "@/lib/useUpgradeRequired";

const fetchMock = vi.fn();
const policy = (web: string | null) => new Response(JSON.stringify({ minimum_versions: { web, android: null, ios: null } }),
  { status: 200, headers: { "content-type": "application/json" } });

/** The root's rule (`App`): the screen INSTEAD of the app while the state is set. */
function Root({ reload }: { reload: () => void }) {
  return useUpgradeRequired() ? <UpdateRequiredScreen reload={reload} /> : <p>the app</p>;
}

beforeEach(() => {
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
  markUpgradeRequired();
});
afterEach(() => {
  vi.unstubAllGlobals();
  clearUpgradeRequired();
});

describe("UpdateRequiredScreen", () => {
  it("replaces the app while the state is set, with the shared copy and a real heading", () => {
    render(<Root reload={() => {}} />);
    expect(screen.queryByText("the app")).toBeNull();
    expect(screen.getByRole("heading", { level: 1, name: UPDATE_REQUIRED_TITLE })).toBeTruthy();
    expect(screen.getByText(UPDATE_REQUIRED_BODY_WEB)).toBeTruthy();
    expect(screen.getByText(UPDATE_REQUIRED_KEPT_NOTE)).toBeTruthy();
    expect(screen.getByRole("status").textContent).toBe("");
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("Reload reloads the page and nothing else", async () => {
    const reload = vi.fn();
    localStorage.setItem("kept", "1");
    render(<Root reload={reload} />);
    await userEvent.click(screen.getByRole("button", { name: UPDATE_REQUIRED_RELOAD }));
    expect(reload).toHaveBeenCalledTimes(1);
    expect(fetchMock).not.toHaveBeenCalled();
    expect(localStorage.getItem("kept")).toBe("1");
    localStorage.removeItem("kept");
  });

  it("Check again brings the app back when this build is no longer under the floor", async () => {
    fetchMock.mockResolvedValue(policy(null));
    render(<Root reload={() => {}} />);
    await userEvent.click(screen.getByRole("button", { name: UPDATE_REQUIRED_CHECK_AGAIN }));
    await waitFor(() => expect(screen.getByText("the app")).toBeTruthy());
    expect(upgradeRequired()).toBe(false);
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/client-policy");
    expect(init.credentials).toBe("omit");
  });

  it("Check again says so when the version is still not supported", async () => {
    fetchMock.mockResolvedValue(policy("999.0"));
    render(<Root reload={() => {}} />);
    await userEvent.click(screen.getByRole("button", { name: UPDATE_REQUIRED_CHECK_AGAIN }));
    await waitFor(() => expect(screen.getByRole("status").textContent).toBe(UPDATE_REQUIRED_STILL));
    expect(upgradeRequired()).toBe(true);
  });

  it("Check again says it couldn't check when the read fails, and stays", async () => {
    fetchMock.mockRejectedValue(new TypeError("Failed to fetch"));
    render(<Root reload={() => {}} />);
    await userEvent.click(screen.getByRole("button", { name: UPDATE_REQUIRED_CHECK_AGAIN }));
    await waitFor(() => expect(screen.getByRole("status").textContent).toBe(UPDATE_REQUIRED_CHECK_FAILED));
    expect(upgradeRequired()).toBe(true);
    expect(screen.getByRole("button", { name: UPDATE_REQUIRED_CHECK_AGAIN })).toHaveProperty("disabled", false);
  });
});
