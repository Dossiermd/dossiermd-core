import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { RecoveryCancelPage, parseRecoveryCancelFragment } from "./RecoveryCancelPage";

function renderAt(pathWithQuery: string, hash: string) {
  window.history.replaceState(null, "", `/recovery/cancel${hash}`);
  return render(
    <MemoryRouter initialEntries={[pathWithQuery]}>
      <Routes>
        <Route path="/recovery/cancel" element={<RecoveryCancelPage />} />
      </Routes>
    </MemoryRouter>,
  );
}

describe("RecoveryCancelPage (C2 unauthenticated HSM cancel/veto)", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    window.history.replaceState(null, "", "/");
  });

  it("parses hold and break-glass fragments accurately", () => {
    expect(parseRecoveryCancelFragment("#h=hold-1&t=tok-1", null)).toEqual({
      kind: "hold",
      id: "hold-1",
      token: "tok-1",
    });
    expect(parseRecoveryCancelFragment("#r=req-9&t=tok-9", "breakglass")).toEqual({
      kind: "breakglass",
      id: "req-9",
      token: "tok-9",
    });
    expect(parseRecoveryCancelFragment("", null)).toBeNull();
    expect(parseRecoveryCancelFragment("#h=hold-1", null)).toBeNull();
  });

  it("posts hold cancellation directly to /recovery-hsm/public/holds/cancel without login", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ status: "cancelled" }), {
        status: 200,
        headers: { "content-type": "application/json" },
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    renderAt("/recovery/cancel", "#h=hold-abc&t=secret-cancel-tok");
    expect(window.location.hash).toBe("");

    await userEvent.click(screen.getByRole("button", { name: "Cancel recovery request" }));
    await waitFor(() => expect(screen.getByText("Recovery request cancelled")).toBeTruthy());

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/recovery-hsm/public/holds/cancel");
    expect(init.method).toBe("POST");
    expect(JSON.parse(String(init.body))).toEqual({
      hold_id: "hold-abc",
      token: "secret-cancel-tok",
    });
  });

  it("posts break-glass veto directly to /recovery-hsm/public/breakglass/veto", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ status: "vetoed" }), {
        status: 200,
        headers: { "content-type": "application/json" },
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    renderAt("/recovery/cancel?kind=breakglass", "#r=req-xyz&t=secret-veto-tok");
    await userEvent.click(screen.getByRole("button", { name: "Veto emergency access" }));
    await waitFor(() => expect(screen.getByText("Emergency access vetoed")).toBeTruthy());

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/recovery-hsm/public/breakglass/veto");
    expect(JSON.parse(String(init.body))).toEqual({
      request_id: "req-xyz",
      token: "secret-veto-tok",
    });
  });

  const hold = { path: "/recovery/cancel", hash: "#h=hold-abc&t=tok", button: "Cancel recovery request" };
  const emergency = { path: "/recovery/cancel?kind=breakglass", hash: "#r=req-xyz&t=tok", button: "Veto emergency access" };
  it.each([
    [hold, 200, { status: "already_released" }, "This recovery already went through"],
    [hold, 200, { status: "superseded" }, "This link is for an earlier request"],
    [hold, 400, {}, "We couldn't use this link"],
    [emergency, 200, { status: "already_released" }, "This emergency access was already released"],
    [emergency, 400, {}, "We couldn't use this link"],
  ])("never says a late link stopped the request (%o, %i, %o)", async (link, status, body, title) => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(JSON.stringify(body), { status })));
    renderAt(link.path, link.hash);
    await userEvent.click(screen.getByRole("button", { name: link.button }));
    expect(await screen.findByText(title)).toBeTruthy();
    expect(screen.queryByText("Recovery request cancelled")).toBeNull();
    expect(screen.queryByText("Emergency access vetoed")).toBeNull();
    expect(screen.getByRole("link", { name: "Go to sign in" })).toBeTruthy();
  });

  it("does not guess when the answer is unreadable", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response("<html>", { status: 200 })));
    renderAt(hold.path, hold.hash);
    await userEvent.click(screen.getByRole("button", { name: hold.button }));
    expect(await screen.findByText(/We couldn't confirm that this was cancelled/)).toBeTruthy();
    expect(screen.queryByText("Recovery request cancelled")).toBeNull();
  });

  it("shows invalid-link state when fragment is missing", () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    renderAt("/recovery/cancel", "");
    expect(screen.getByText("Invalid recovery-cancel link")).toBeTruthy();
    expect(fetchMock).not.toHaveBeenCalled();
  });
});
