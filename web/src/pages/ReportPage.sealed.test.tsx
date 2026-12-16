/** ADR-0061 recipient side: a device-sealed report is fetched as ciphertext and opened here in
 *  memory. The link key stays in the fragment and the password never leaves the page: only
 *  the derived `X-Share-Auth` proof is sent. A header that disagrees with the meta is refused. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { LINK_KEY_MISSING } from "@/lib/outwardSharing";
import { frame, KDF_PARAMS, metaJson, passwordKeys, sealEnvelope, type OutwardPurpose } from "@/lib/outwardSeal";
import { b64uEncode, utf8Bytes } from "@/lib/tnoCrypto";
import { dropCapability, landReady } from "@/test/capability";
import { fetchUrl } from "@/test/fetchUrl";
import { ReportPage } from "./ReportPage";

vi.mock("@/components/ReportView", () => ({
  ReportView: ({ report }: { report: { member_name: string } }) => <p>REPORT BODY {report.member_name}</p>,
}));

const REPORT = { member_name: "Jane Doe", generated_at: "2026-12-05T09:00:00Z", expires_at: "2026-12-12T09:00:00Z", sections: [] };
const BLOB = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
const K_LINK = new Uint8Array(32).fill(9);
const K_B64 = b64uEncode(K_LINK);
const PASSWORD = "ABCD-EFGH-JKMN";
const SALT = new Uint8Array(16).fill(3);

async function envelope(opts: { purpose?: OutwardPurpose; pwRoot?: Uint8Array | null } = {}) {
  const body = utf8Bytes(JSON.stringify(REPORT));
  const meta = metaJson({ asOf: "2026-12-05T09:00:00Z", contentType: "application/json", filename: null, subjectLabel: null });
  return sealEnvelope({
    purpose: opts.purpose ?? "report",
    blobId: BLOB,
    plaintext: frame(meta, body),
    kLink: K_LINK,
    pwRoot: opts.pwRoot ?? null,
  });
}

interface Seen {
  sealed: Array<{ auth: string | null; body: string; url: string }>;
  wire: string[];
}

async function mount(url: string, meta: object, sealed: (auth: string | null) => Response | Promise<Response>) {
  const seen: Seen = { sealed: [], wire: [] };
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const u = fetchUrl(input);
    const headers = new Headers(init?.headers);
    const body = typeof init?.body === "string" ? init.body : "";
    seen.wire.push(u.href, body, JSON.stringify([...headers.entries()]));
    if (u.pathname.endsWith("/capabilities/report/meta")) {
      return new Response(JSON.stringify(meta), { status: 200, headers: { "content-type": "application/json" } });
    }
    if (u.pathname.endsWith("/capabilities/report/sealed")) {
      seen.sealed.push({ auth: headers.get("X-Share-Auth"), body, url: u.href });
      return sealed(headers.get("X-Share-Auth"));
    }
    return new Promise<Response>(() => {});
  });
  const { cleanPath, open } = await landReady(url);
  for (const call of open.mock.calls) seen.wire.push(JSON.stringify(call));
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={[cleanPath]}>
        <Routes>
          <Route path="/report" element={<ReportPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return seen;
}

const bytes = (b: Uint8Array) => new Response(b.slice().buffer, { status: 200, headers: { "content-type": "application/octet-stream" } });

afterEach(() => {
  cleanup();
  dropCapability();
  vi.restoreAllMocks();
});

describe("a device-sealed report link", () => {
  it("opens with the fragment's key and never sends it", async () => {
    const env = await envelope();
    const seen = await mount(`/report#token=tok_1&k=${K_B64}`, { requires_password: false, expires_at: REPORT.expires_at, sealed: true, needs_link_key: true, kdf: null }, () => bytes(env));
    expect(await screen.findByText("REPORT BODY Jane Doe")).toBeTruthy();
    expect(seen.sealed).toHaveLength(1);
    expect(seen.sealed[0].auth).toBeNull();
    expect(seen.wire.join("\n")).not.toContain(K_B64);
  });

  it("says the key is missing and fetches nothing when the fragment has none", async () => {
    const seen = await mount("/report#token=tok_1", { requires_password: false, expires_at: REPORT.expires_at, sealed: true, needs_link_key: true, kdf: null }, () => bytes(new Uint8Array()));
    expect(await screen.findByText(LINK_KEY_MISSING)).toBeTruthy();
    expect(seen.sealed).toHaveLength(0);
  });

  it("refuses an envelope whose purpose is not a report's", async () => {
    const env = await envelope({ purpose: "document" });
    await mount(`/report#token=tok_1&k=${K_B64}`, { requires_password: false, expires_at: REPORT.expires_at, sealed: true, needs_link_key: true, kdf: null }, () => bytes(env));
    expect(await screen.findByText("Couldn't load this report")).toBeTruthy();
    expect(screen.queryByText(/REPORT BODY/)).toBeNull();
  });

  it("refuses an envelope whose flags differ from the meta (a password layer the meta never named)", async () => {
    const { pwRoot } = await passwordKeys(PASSWORD, SALT);
    const env = await envelope({ pwRoot });
    await mount(`/report#token=tok_1&k=${K_B64}`, { requires_password: false, expires_at: REPORT.expires_at, sealed: true, needs_link_key: true, kdf: null }, () => bytes(env));
    expect(await screen.findByText("Couldn't load this report")).toBeTruthy();
    expect(screen.queryByText(/REPORT BODY/)).toBeNull();
  }, 60_000);

  it.each([true, false])(
    "refuses a keyed link whose meta says it is not sealed (password %s): no gate, no report read",
    async (requiresPassword) => {
      const seen = await mount(
        `/report#token=tok_1&k=${K_B64}`,
        { requires_password: requiresPassword, expires_at: REPORT.expires_at, sealed: false },
        () => bytes(new Uint8Array()),
      );
      expect(await screen.findByText("Report unavailable")).toBeTruthy();
      expect(screen.queryByLabelText(/password/i)).toBeNull();
      // Only the meta probe went out: never the legacy report read (which could carry a password).
      await new Promise((r) => setTimeout(r, 20));
      const reads = seen.wire.filter((w) => w.startsWith("http") && !w.endsWith("/capabilities/report/meta") && w.includes("/capabilities/report"));
      expect(reads).toEqual([]);
      expect(seen.wire.join("\n")).not.toContain(K_B64);
    },
  );

  it("sends only the derived proof for a password, never the password itself", async () => {
    const keys = await passwordKeys(PASSWORD, SALT);
    const env = await envelope({ pwRoot: keys.pwRoot });
    const proof = b64uEncode(keys.auth);
    const seen = await mount(
      `/report#token=tok_1&k=${K_B64}`,
      { requires_password: true, expires_at: REPORT.expires_at, sealed: true, needs_link_key: true, kdf: { salt: b64uEncode(SALT), params: KDF_PARAMS } },
      (auth) => (auth === proof ? bytes(env) : new Response(JSON.stringify({ detail: "wrong" }), { status: 401, headers: { "content-type": "application/json" } })),
    );
    fireEvent.change(await screen.findByLabelText(/password/i), { target: { value: PASSWORD } });
    fireEvent.submit(screen.getByLabelText(/password/i).closest("form")!);
    expect(await screen.findByText("REPORT BODY Jane Doe", undefined, { timeout: 30_000 })).toBeTruthy();
    await waitFor(() => expect(seen.sealed[seen.sealed.length - 1]?.auth).toBe(proof));
    const wire = seen.wire.join("\n");
    expect(wire).not.toContain(PASSWORD);
    expect(wire).not.toContain(PASSWORD.replace(/-/g, ""));
    expect(wire).not.toContain(K_B64);
  }, 60_000);
});
