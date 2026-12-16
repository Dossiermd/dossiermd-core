// The confirmations are consent to ONE exact policy. A policy replaced by any route other
// than the form's own reload — the cache cleared at a session boundary in another tab and
// re-fetched after a deploy changed the versions — must start unchecked, or the request
// would record consent to wording that was never shown unticked.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { api } from "@/lib/api";
import { setUserTimeZone } from "@/lib/utils";
import { AccountAcceptanceFields, useAccountAcceptance } from "./AccountAcceptanceFields";
import { accountAcceptance, accountPolicy } from "./AccountAcceptanceFields.fixtures";

vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  return { ...actual, api: { ...actual.api, accountPolicy: vi.fn() } };
});

function Harness() {
  const state = useAccountAcceptance();
  return (
    <>
      <AccountAcceptanceFields state={state} />
      <output data-testid="acceptance">{JSON.stringify(state.acceptance)}</output>
    </>
  );
}

function mount() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <Harness />
    </QueryClientProvider>,
  );
  return qc;
}

async function tickAll() {
  for (const checkbox of await screen.findAllByRole("checkbox")) await userEvent.click(checkbox);
}

describe("useAccountAcceptance", () => {
  it("keeps acceptance available when device timezone discovery is unavailable", async () => {
    vi.mocked(api.accountPolicy).mockResolvedValue(accountPolicy);
    const discovery = vi.spyOn(Intl, "DateTimeFormat").mockImplementation(() => { throw new Error("Unavailable runtime"); });
    try {
      mount();
      await tickAll();
      expect(JSON.parse(screen.getByTestId("acceptance").textContent!).timezone).toBeNull();
    } finally {
      discovery.mockRestore();
    }
  });
  it("sends the confirmed versions and the signer's own timezone", async () => {
    vi.mocked(api.accountPolicy).mockResolvedValue(accountPolicy);
    mount();
    await tickAll();
    expect(JSON.parse(screen.getByTestId("acceptance").textContent!)).toEqual(accountAcceptance);
  });

  it("uses the device's zone even when another account's preference is set on the tab", async () => {
    vi.mocked(api.accountPolicy).mockResolvedValue(accountPolicy);
    setUserTimeZone("Pacific/Chatham");
    try {
      mount();
      await tickAll();
      const sent = JSON.parse(screen.getByTestId("acceptance").textContent!);
      expect(sent.timezone).toBe(Intl.DateTimeFormat().resolvedOptions().timeZone);
      expect(sent.timezone).not.toBe("Pacific/Chatham");
    } finally {
      setUserTimeZone(null);
    }
  });

  it("starts a replaced policy unchecked, whatever replaced it", async () => {
    vi.mocked(api.accountPolicy).mockResolvedValue(accountPolicy);
    const qc = mount();
    await tickAll();
    const changed = { ...accountPolicy, health_consent_version: "2026-11-01" };
    act(() => qc.setQueryData(["account-policy"], changed));
    for (const checkbox of await screen.findAllByRole("checkbox")) {
      expect(checkbox).toHaveProperty("checked", false);
    }
    expect(screen.getByTestId("acceptance").textContent).toBe("null");
  });

  it("offers the canonical retry when the policy can't be read", async () => {
    vi.mocked(api.accountPolicy).mockRejectedValueOnce(new Error("offline")).mockResolvedValue(accountPolicy);
    mount();
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toMatch(/could not load the account terms and consent/i);
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findAllByRole("checkbox")).toHaveLength(3);
  });

  it("shows no policy link the server has not named, and still accepts", async () => {
    vi.mocked(api.accountPolicy).mockResolvedValue({ ...accountPolicy, terms_url: null, privacy_url: null });
    mount();
    await tickAll();
    expect(screen.queryByRole("link")).toBeNull();
    expect(JSON.parse(screen.getByTestId("acceptance").textContent!)).toEqual(accountAcceptance);
  });

  it("links only the document the server names", async () => {
    vi.mocked(api.accountPolicy).mockResolvedValue({ ...accountPolicy, terms_url: null });
    mount();
    const links = await screen.findAllByRole("link");
    expect(links.map((link) => [link.textContent, link.getAttribute("href")])).toEqual([
      ["Privacy Policy", accountPolicy.privacy_url],
    ]);
  });

  it("never links a policy address that is not https", async () => {
    vi.mocked(api.accountPolicy).mockResolvedValue({
      ...accountPolicy, terms_url: "javascript:alert(1)", privacy_url: "http://example.test/privacy",
    });
    mount();
    await tickAll();
    expect(screen.queryByRole("link")).toBeNull();
  });
});
