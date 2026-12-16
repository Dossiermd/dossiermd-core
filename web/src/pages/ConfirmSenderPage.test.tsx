import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { ApiError, NetworkError } from "@/lib/api";
import { StrictMode } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { dropCapability, landOn, TEST_HANDLE } from "@/test/capability";
import { ConfirmSenderPage } from "./ConfirmSenderPage";

const api = vi.hoisted(() => ({ verifyTrustedSender: vi.fn() }));
vi.mock("@/lib/api", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/lib/api")>(), api,
}));

function renderAt(url: string) {
  const { cleanPath } = landOn(url);
  return render(
    <StrictMode>
      <MemoryRouter initialEntries={[cleanPath]}>
        <ConfirmSenderPage />
      </MemoryRouter>
    </StrictMode>,
  );
}

beforeEach(() => {
  api.verifyTrustedSender.mockReset();
});
afterEach(() => { cleanup(); dropCapability(); });

describe("ConfirmSenderPage", () => {
  it("confirms nothing on landing (even under StrictMode), then once on the explicit click", async () => {
    api.verifyTrustedSender.mockResolvedValue({ confirmed: true });
    renderAt("/confirm-sender#token=tok_abcdefghijklmnop");
    const button = await screen.findByRole("button", { name: "Confirm address" });
    expect(api.verifyTrustedSender).not.toHaveBeenCalled();
    fireEvent.click(button);
    expect(await screen.findByText("Address confirmed")).toBeTruthy();
    expect(screen.getByText("Email from this address will now be read straight away.")).toBeTruthy();
    expect(api.verifyTrustedSender).toHaveBeenCalledTimes(1);
    expect(api.verifyTrustedSender).toHaveBeenCalledWith(TEST_HANDLE);
  });

  it("reports an expired or used link as the uniform unavailable answer", async () => {
    api.verifyTrustedSender.mockRejectedValue(new ApiError(404, "x", { code: "capability_unavailable" }));
    renderAt("/confirm-sender#token=tok_abcdefghijklmnop");
    fireEvent.click(await screen.findByRole("button", { name: "Confirm address" }));
    expect(await screen.findByText("This link has expired or was already used.")).toBeTruthy();
  });

  it("refuses the retired query link without opening or confirming anything", async () => {
    renderAt("/confirm-sender?token=tok_abcdefghijklmnop");
    expect(await screen.findByText("This link format has expired. Ask for a new link.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Confirm address" })).toBeNull();
    expect(api.verifyTrustedSender).not.toHaveBeenCalled();
    expect(document.body.innerHTML).not.toContain("tok_abcdefghijklmnop");
  });

  it("without an opened link says how to reopen it and never calls the server", async () => {
    render(<MemoryRouter initialEntries={["/confirm-sender"]}><ConfirmSenderPage /></MemoryRouter>);
    expect(await screen.findByText("Reopen the original email link, or enter the email code in DossierMD.")).toBeTruthy();
    await waitFor(() => expect(api.verifyTrustedSender).not.toHaveBeenCalled());
  });
});

describe("ConfirmSenderPage — explicit answers versus unavailable responses", () => {
  it("shows used-link copy for a false answer", async () => {
    api.verifyTrustedSender.mockResolvedValue({ confirmed: false });
    renderAt("/confirm-sender#token=fake_token");
    fireEvent.click(await screen.findByRole("button", { name: "Confirm address" }));
    expect(await screen.findByText("This link has expired or was already used.")).toBeTruthy();
  });

  it.each([new NetworkError(), new ApiError(503, "Unavailable")])("shows a fixed retryable error without automatically replaying", async (error) => {
    api.verifyTrustedSender.mockRejectedValue(error);
    renderAt("/confirm-sender#token=fake_token");
    fireEvent.click(await screen.findByRole("button", { name: "Confirm address" }));
    expect(await screen.findByText("Couldn't confirm your address.")).toBeTruthy();
    expect(screen.queryByText("This link has expired or was already used.")).toBeNull();
    expect(api.verifyTrustedSender).toHaveBeenCalledTimes(1);
    api.verifyTrustedSender.mockResolvedValue({ confirmed: true });
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("Address confirmed")).toBeTruthy();
    expect(api.verifyTrustedSender).toHaveBeenCalledTimes(2);
  });
});
