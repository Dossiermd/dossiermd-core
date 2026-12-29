import { JOURNAL_ELSEWHERE_COPY, JOURNAL_UNREADABLE_COPY } from "@/lib/journal";
import {setUserMeasurementPrefs, setUserTimeZone, userMeasurementPrefs} from "@/lib/utils";
import { establishSession as saveTokens, browserReply, storedSession, testBrowserSession } from "@/lib/browserSession.apiTestSupport";
import { access } from "@/lib/browserSession.fixtures";
// Unit tests for the api layer's request() wiring — the one path EVERY call goes through, and
// (until now) entirely unexercised: the story harness replaces mutations with an echo mock and
// never submits, so a wrong verb/path/auth-header, the 401-refresh-retry, the 403 read-only
// remap, 204 handling, and ApiError detail parsing all shipped unverified. We drive real api.*
// methods against a stubbed global.fetch and assert what actually goes over the wire.
//
// The story harness (vitest.setup.ts) globally vi.mock()s "@/lib/api" to echo mutations; undo
// that here so BOTH queries and mutations exercise the real request().
import type { CapabilityHandle } from "@/bootstrap/capability";
import { vi } from "vitest";
vi.unmock("@/lib/api");

import { afterEach, beforeEach, describe, expect, expectTypeOf, it } from "vitest";
import type { Me } from "@/lib/types";
import type { Schemas } from "@/lib/schema";
import {
  ApiError,
  NetworkError,
  type PendingOpaqueSignup,
  RefreshDeferredError,
  REQUEST_TIMEOUT_MS,
  LONG_REQUEST_TIMEOUT_MS,
  WORKOUT_DRAFT_KEY,
  api,
  assistantChatStream,
  clearTokens,
  hasSession,
  sessionIdentity,
  sessionEpoch,
  isSessionRejected,
} from "@/lib/api";
import { fetchUrl } from "@/test/fetchUrl";
import { SCAN_BLOCKED_ERROR, SCAN_PENDING_ERROR } from "@/lib/fileScan";
import { DEVICE_CLOCK_WRONG } from "@/lib/authMessages";
import { outcomeUnknown, UNCONFIRMED_WRITE_MESSAGE } from "@/lib/writeOutcome";
import { renderHook } from "@testing-library/react";
import { resetOfflineState, useOffline } from "@/lib/offlineState";
import {
  b64uDecode,
  b64uEncode,
  concatBytes,
  ed25519PublicKeyFromSeed,
  ed25519Sign,
  sha256,
  utf8Bytes,
  xwingDecaps,
  xwingKeygenDerand,
  type SignedGrantEpochWire,
} from "@/lib/tnoCrypto";
import {
  SERVER_KEYS_UNVERIFIED_MESSAGE,
  SERVER_KEY_MISMATCH_MESSAGE,
  VAULT_UNLOCK_FAILED_MESSAGE,
  clearVaultCustody,
  decryptClientJournalText,
  encryptClientJournalText,
  isOpaqueSession,
  setServerKeyConfirmHandler,
  stashPendingTwofaMuk,
  storeJournalKey,
  storeVaultBundles,
} from "@/lib/vaultCustody";
import { signinAbandoned } from "@/lib/api";
import { hasPrivateOmitted, PRIVATE_OMITTED_HEADER } from "./privateOmitted";

const BASE = "/api";

/** Minimal Response stand-in — request() only touches ok/status/statusText/headers/json().
 *  JSON by default: that content type is how request() tells DossierMD's own 401/403/5xx from
 *  an appliance's, so a stand-in without it would read every error below as a proxy's. */
function resp(status: number, body?: unknown) {
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText: "STATUS_TEXT",
    headers: new Headers({ "content-type": "application/json" }),
    json: async () => browserReply(body),
  } as unknown as Response;
}

const fetchMock = vi.fn();

it("sends the selected family on voice transcription and retains the session on policy refusal", async () => {
  const before = sessionIdentity();
  fetchMock.mockResolvedValue(resp(404, { detail: "feature not available" }));
  await expect(api.transcribeAudio("family-B", new Blob(["audio"]), "hint")).rejects.toMatchObject({
    status: 404, message: "This action is no longer available for this family.",
  });
  const url = fetchUrl(fetchMock.mock.calls[0][0]);
  expect(url.pathname).toBe("/api/voice/transcribe");
  expect(url.searchParams.get("family_id")).toBe("family-B");
  expect(fetchMock).toHaveBeenCalledTimes(1);
  expect(sessionIdentity()).toBe(before);
  expect(hasSession()).toBe(true);
});

const HANDLE = "handle-sentinel" as CapabilityHandle;

function retryResponse(status = 429, header: string | null = "120", seconds = 2) {
  const response = resp(status, { detail: {
    code: status === 503 ? "security_store_unavailable" : "rate_limited",
    message: "safe server message", retry_after_seconds: seconds,
    next_action: "security_check", email_link_available: false,
  } });
  if (header !== null) response.headers.set("Retry-After", header);
  response.headers.set("Date", "Thu, 01 Jan 2026 00:00:00 GMT");
  return response;
}

describe("auth retry transport and owner cooldown", () => {
  afterEach(() => vi.useRealTimers());

  it.each(["current password is incorrect", "two-factor code is required", "invalid two-factor code"])("reauth 400 (%s) retains the session without refresh", async (detail) => {
    const owner = sessionIdentity();
    fetchMock.mockResolvedValue(resp(400, { detail }));
    const error = await api.leaveFamily("fam", { stays: "nothing", take_copy: true, accept_no_owner: false, password: "secret" }).catch((e: unknown) => e);
    expect(error).toMatchObject({ status: 400, message: detail });
    expect(isSessionRejected(error)).toBe(false);
    expect(hasSession()).toBe(true);
    expect(sessionIdentity()).toEqual(owner);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("uses the exact structured security-store outage copy and five-second deadline", async () => {
    const receivedAt = Date.now() / 1000;
    fetchMock.mockResolvedValue(retryResponse(503, "999", 999));
    const error = await api.leaveFamily("fam", { stays: "nothing", take_copy: true, accept_no_owner: false, password: "secret" }).catch((e: unknown) => e);
    expect(error).toMatchObject({ status: 503, retryAfterSeconds: 5,
      message: "Sign-in checks are temporarily unavailable. Try again in 5 seconds." });
    expect((error as ApiError).retryDeadlineEpochSeconds).toBeGreaterThanOrEqual(receivedAt + 5);
    expect(hasSession()).toBe(true);
  });

  it("anchors the deadline to receipt rather than a later body parse", async () => {
    vi.useFakeTimers(); vi.setSystemTime(new Date("2026-01-01T00:00:00Z"));
    const receivedAt = Date.now() / 1000;
    let release!: (body: unknown) => void;
    const response = retryResponse();
    response.json = () => new Promise((resolve) => { release = resolve; });
    fetchMock.mockResolvedValue(response);
    const pending = api.opaqueLoginFinish({ ceremony_id: "ceremony", ke3: "proof" }).catch((e: unknown) => e);
    await vi.advanceTimersByTimeAsync(0);
    await vi.advanceTimersByTimeAsync(10_000);
    release({ detail: { code: "rate_limited", message: "Wait", retry_after_seconds: 2 } });
    expect(await pending).toMatchObject({ retryAfterSeconds: 120, retryDeadlineEpochSeconds: receivedAt + 120 });
  });

  it("never displays an unrecognized validation object containing submitted secrets", async () => {
    fetchMock.mockResolvedValue(resp(422, { detail: { input: { password: "secret-password" } } }));
    await expect(api.opaqueLoginFinish({ ceremony_id: "ceremony", ke3: "proof" })).rejects.toMatchObject({ message: "STATUS_TEXT" });
  });

  it("keeps refresh cooldown available on self-hosted origins without WebCrypto", async () => {
    vi.stubGlobal("crypto", { randomUUID: crypto.randomUUID.bind(crypto), getRandomValues: crypto.getRandomValues.bind(crypto) });
    fetchMock.mockResolvedValueOnce(resp(401, { detail: "expired" })).mockResolvedValueOnce(retryResponse());
    expect(await api.me().catch((e: unknown) => e)).toBeInstanceOf(RefreshDeferredError);
    fetchMock.mockReset().mockResolvedValue(resp(401, { detail: "expired" }));
    expect(await api.me().catch((e: unknown) => e)).toBeInstanceOf(RefreshDeferredError);
    expect(fetchMock.mock.calls.filter(([url]) => url.endsWith("/auth/refresh"))).toHaveLength(0);
  });

  it.each([429, 503])("shares one refresh %s deadline across twenty reads and preserves local content", async (status) => {
    vi.useFakeTimers(); vi.setSystemTime(new Date("2026-01-01T00:00:00Z"));
    localStorage.setItem("dm.workout.draft", "draft sentinel");
    localStorage.setItem("journal-draft:person:date", "journal sentinel");
    const originalTokens = localStorage.getItem("mm-tokens");
    const generation = sessionEpoch();
    let refreshes = 0;
    fetchMock.mockImplementation(async (url: string, init: RequestInit) => {
      if (url.endsWith("/auth/refresh")) {
        refreshes++;
        return retryResponse(status, status === 503 ? "5" : "120");
      }
      expect(new Headers(init.headers).get("authorization")).toBe("Bearer tok-A");
      return resp(401, { detail: "access expired" });
    });
    const errors = await Promise.all(Array.from({ length: 20 }, () => api.me().catch((e: unknown) => e)));
    const duration = status === 503 ? 5 : 120;
    for (const error of errors) {
      expect(error).toBeInstanceOf(RefreshDeferredError);
      expect(error).toBeInstanceOf(NetworkError);
      expect(error).toMatchObject({ retry: { retryAfterSeconds: duration, deadlineEpochSeconds: Date.now() / 1000 + duration } });
    }
    expect(refreshes).toBe(1);
    expect(new Set(errors).size).toBe(1);
    await Promise.all(Array.from({ length: 20 }, () => api.me().catch((e: unknown) => e)));
    expect(refreshes).toBe(1);
    expect(localStorage.getItem("mm-tokens")).toBe(originalTokens);
    expect(localStorage.getItem("dm.workout.draft")).toBe("draft sentinel");
    expect(localStorage.getItem("journal-draft:person:date")).toBe("journal sentinel");
    expect(sessionEpoch()).toBe(generation);
    await vi.advanceTimersByTimeAsync(duration * 1000);
    await Promise.all(Array.from({ length: 20 }, () => api.me().catch((e: unknown) => e)));
    expect(refreshes).toBe(2);
  });

  it("does not publish a delayed old-owner cooldown into a replacement session", async () => {
    let release!: (response: Response) => void;
    fetchMock.mockImplementation((url: string) => url.endsWith("/auth/refresh")
      ? new Promise<Response>((resolve) => { release = resolve; })
      : Promise.resolve(resp(401, { detail: "expired" })));
    const pending = api.me().catch((e: unknown) => e);
    await vi.waitFor(() => expect(release).toBeTypeOf("function"));
    await saveTokens({ access_token: "tok-new", refresh_token: "ref-new", token_type: "bearer" });
    release(retryResponse());
    expect(await pending).toMatchObject({ message: "Your session changed. Try again." });
    fetchMock.mockReset().mockResolvedValueOnce(resp(401, { detail: "expired" }))
      .mockResolvedValueOnce(resp(200, { access_token: "tok-next", refresh_token: "ref-next", token_type: "bearer" }))
      .mockResolvedValueOnce(resp(200, { id: "new-owner" }));
    expect(await api.me()).toEqual({ id: "new-owner" });
    expect(fetchMock.mock.calls.filter(([url]) => url.endsWith("/auth/refresh"))).toHaveLength(1);
  });

  it("does not publish a delayed sign-in refusal into a replacement session", async () => {
    let release!: (body: unknown) => void;
    const response = retryResponse();
    response.json = () => new Promise((resolve) => { release = resolve; });
    fetchMock.mockResolvedValue(response);
    const pending = api.opaqueLoginFinish({ ceremony_id: "ceremony", ke3: "proof" }).catch((e: unknown) => e);
    await vi.waitFor(() => expect(release).toBeTypeOf("function"));
    // The named mutation lock drains the first response before another sign-in can publish.
    clearTokens();
    release({ detail: { code: "rate_limited" } });
    const error = await pending;
    expect(error).toBeInstanceOf(NetworkError);
    expect(error).not.toBeInstanceOf(ApiError);
    expect(error).toMatchObject({ message: "Your session changed. Try again." });
    await saveTokens({ access_token: "replacement", refresh_token: "replacement-refresh", token_type: "bearer" });
    expect(hasSession()).toBe(true);
  });

  it("clears cooldown on a credential replacement within the same session", async () => {
    fetchMock.mockResolvedValueOnce(resp(401, { detail: "expired" })).mockResolvedValueOnce(retryResponse());
    expect(await api.me().catch((e: unknown) => e)).toBeInstanceOf(RefreshDeferredError);
    await saveTokens({ access_token: "updated", refresh_token: "updated-refresh", token_type: "bearer" }, { continuesSession: true });
    fetchMock.mockReset().mockResolvedValueOnce(resp(401, { detail: "expired" }))
      .mockResolvedValueOnce(resp(200, { access_token: "renewed", refresh_token: "renewed-refresh", token_type: "bearer" }))
      .mockResolvedValueOnce(resp(200, { id: "same-owner" }));
    expect(await api.me()).toEqual({ id: "same-owner" });
  });

  it.each([
    ["120", 2, 120], [null, 9, 9], [null, 0, 60], ["garbage", 9, 60],
    ["Thu, 01 Jan 2026 00:02:00 GMT", 2, 120],
  ])("retains authoritative header %s, structured fields and receipt deadline", async (header, body, seconds) => {
    vi.useFakeTimers(); vi.setSystemTime(new Date("2026-01-01T06:00:00Z"));
    fetchMock.mockResolvedValue(retryResponse(429, header as string | null, body as number));
    await expect(api.opaqueLoginFinish({ ceremony_id: "ceremony", ke3: "proof" })).rejects.toMatchObject({
      status: 429, retryAfterSeconds: seconds, retryDeadlineEpochSeconds: Date.now() / 1000 + Number(seconds),
      detail: { next_action: "security_check", email_link_available: false },
    });
  });

  it("retains a request ID and retry metadata on the same response", async () => {
    const response = retryResponse();
    response.headers.set("X-Request-ID", "d2959ed8-d071-45dd-970b-ad3570aeeae6");
    fetchMock.mockResolvedValue(response);
    await expect(api.leaveFamily("fam", { stays: "nothing", take_copy: true, accept_no_owner: false, password: "secret" })).rejects.toMatchObject({
      status: 429, requestId: "d2959ed8-d071-45dd-970b-ad3570aeeae6", retryAfterSeconds: 120,
      detail: { code: "rate_limited" },
    });
  });

  it("fences an assistant denial whose body arrives after its session changes", async () => {
    let release!: (body: unknown) => void;
    const response = retryResponse();
    response.json = () => new Promise((resolve) => { release = resolve; });
    fetchMock.mockResolvedValue(response);
    const pending = assistantChatStream("fam", { question: "test" }, () => {}).catch((e: unknown) => e);
    await vi.waitFor(() => expect(release).toBeTypeOf("function"));
    await saveTokens({ access_token: "replacement", refresh_token: "replacement-refresh", token_type: "bearer" });
    release({ detail: { code: "rate_limited" } });
    const error = await pending;
    expect(error).toBeInstanceOf(NetworkError);
    expect(error).not.toBeInstanceOf(ApiError);
    expect(hasSession()).toBe(true);
  });

  it("retains retry metadata on a failed assistant stream response", async () => {
    const response = retryResponse();
    response.headers.set("X-Request-ID", "d2959ed8-d071-45dd-970b-ad3570aeeae6");
    fetchMock.mockResolvedValue(response);
    await expect(assistantChatStream("fam", { question: "test" }, () => {})).rejects.toMatchObject({
      status: 429, requestId: "d2959ed8-d071-45dd-970b-ad3570aeeae6",
      retryAfterSeconds: 120, detail: { code: "rate_limited" },
    });
  });
});

beforeEach(async () => {
  localStorage.clear();
  resetOfflineState();
  await saveTokens({ access_token: "tok-A", refresh_token: "ref-A", token_type: "bearer" });
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

function lastCall() {
  return fetchMock.mock.calls[fetchMock.mock.calls.length - 1] as [string, RequestInit];
}

describe("additive account format contract", () => {
  const oldMe: Me = {
    id: "format-owner", email: "format@example.com", email_status: "unchecked",
    display_name: "Format", is_superuser: false, is_demo: false, country: "GB",
    timezone: "Asia/Kathmandu", temperature_unit: null, unit_system: null,
    hidden_features: ["cycle"], favorite_hubs: [], onboarding: { welcome: "done" },
    disclaimer_acknowledged_at: null, units: [],
  };

  it("accepts the pre-package me payload with absent styles", async () => {
    expectTypeOf<Parameters<typeof api.updateProfile>[0]>().toEqualTypeOf<Schemas["ProfileUpdate"]>();
    fetchMock.mockResolvedValueOnce(resp(200, oldMe));
    const me = await api.me();
    expect(me.date_style).toBeUndefined();
    expect(me.time_style).toBeUndefined();
    expect(me.hidden_features).toEqual(["cycle"]);
    expect(me.onboarding).toEqual({ welcome: "done" });
  });

  it("sends independent explicit and null styles without adding omitted fields", async () => {
    fetchMock.mockResolvedValue(resp(200, { ...oldMe, date_style: "long", time_style: null }));
    const updated = await api.updateProfile({ date_style: "long", time_style: null });
    expect(updated.date_style).toBe("long");
    expect(updated.time_style).toBeNull();
    expect(lastCall()[0]).toBe(`${BASE}/me`);
    expect(lastCall()[1].method).toBe("PATCH");
    expect(JSON.parse(lastCall()[1].body as string)).toEqual({ date_style: "long", time_style: null });
    await api.updateProfile({ unit_system: "imperial" });
    expect(JSON.parse(lastCall()[1].body as string)).toEqual({ unit_system: "imperial" });
  });

  it("keeps the session when a style is refused with JSON 422", async () => {
    fetchMock.mockResolvedValueOnce(resp(422, {
      detail: [{ loc: ["body", "time_style"], type: "literal_error", msg: "Invalid style" }],
    }));
    await expect(api.updateProfile({ time_style: "h12" })).rejects.toMatchObject({ status: 422 });
    expect(hasSession()).toBe(true);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});

describe("request(): method, path, headers, body", () => {
  it("requests recent changes with existing audit filters and preserves default-all callers", async () => {
    fetchMock.mockResolvedValue(resp(200, []));
    await api.auditLog("f1", {
      view: "recent_changes", action: "record_create", actor: "system",
      q: "Action recorded.", start: "2026-10-16T09:00:00Z", end: "2026-10-16T10:00:00Z",
    }, { limit: 6, cursor: "older-1" });
    const [url, init] = lastCall();
    const parsed = fetchUrl(url);
    expect(init.method ?? "GET").toBe("GET");
    expect(parsed.pathname).toBe("/api/families/f1/audit");
    expect(Object.fromEntries(parsed.searchParams)).toEqual({
      view: "recent_changes", limit: "6", cursor: "older-1", action: "record_create", actor: "system",
      q: "Action recorded.", start: "2026-10-16T09:00:00Z", end: "2026-10-16T10:00:00Z",
    });
    await api.auditLog("f1");
    expect(lastCall()[0]).toBe(`${BASE}/families/f1/audit?limit=500`);
    await api.auditLog("f1", { view: "all" });
    expect(fetchUrl(lastCall()[0]).searchParams.get("view")).toBe("all");
  });

  it("passes catalogue queries unchanged and preserves canonical labels and empty codes", async () => {
    const body = { concepts: [
      { label: "Myocardial infarction", icd10: "", snomed: "", loinc: "", category: "Condition" },
      { label: "Previous myocardial infarction", icd10: "I25.2", snomed: "", loinc: "", category: "Condition" },
    ] };
    fetchMock.mockResolvedValue(resp(200, body));
    expect(await api.conditionCatalog("f1", { q: "heart attack", category: "Condition" })).toEqual(body);
    const [url, init] = lastCall();
    const query = fetchUrl(url).searchParams;
    expect(fetchUrl(url).pathname).toBe(`${BASE}/families/f1/condition-catalog`);
    expect(query.get("q")).toBe("heart attack");
    expect(query.get("category")).toBe("Condition");
    expect(new Headers(init.headers).get("authorization")).toBe("Bearer tok-A");
    expect(await api.conditionCatalog("f2")).toEqual(body);
    expect(lastCall()[0]).toBe(`${BASE}/families/f2/condition-catalog`);
  });

  it("resends an assessment's key after its response is lost", async () => {
    const body = { member_id: "m1", questionnaire_key: "mrc", taken_on: "2026-10-13", answers: { q1: 2 } };
    const options = { idempotencyKey: "assessment-stable-key" };
    fetchMock.mockRejectedValueOnce(new TypeError("lost response"));
    await expect(api.createAssessment("f1", body, options)).rejects.toThrow();
    fetchMock.mockResolvedValueOnce(resp(201, { id: "assessment-1" }));
    await api.createAssessment("f1", body, options);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    for (const [url, init] of fetchMock.mock.calls) {
      expect(url).toBe(`${BASE}/families/f1/assessments`);
      expect(new Headers(init.headers).get("Idempotency-Key")).toBe(options.idempotencyKey);
    }
  });

  it("reads public share metadata with the handle in a header and no session token", async () => {
    const meta = { protected: true };
    fetchMock.mockResolvedValue(resp(200, meta));
    expect(await api.getShareMeta(HANDLE)).toEqual(meta);
    const [url, init] = lastCall();
    // A POST to a fixed path; the handle rides a header, never the URL.
    expect(url).toBe(`${BASE}/capabilities/document/meta`);
    expect(init.method).toBe("POST");
    const headers = new Headers(init.headers);
    expect(headers.get("X-Capability-Handle")).toBe(HANDLE);
    expect(headers.has("X-Share-Password")).toBe(false);
    expect(headers.has("authorization")).toBe(false);
  });

  it("resends a hub create's Idempotency-Key after an unanswered response", async () => {
    fetchMock.mockRejectedValueOnce(new TypeError("lost response"));
    const body = { mode: "blank" as const, title: "Energy" };
    const options = { idempotencyKey: "stable-hub-key" };
    await expect(api.createHub("f1", "m1", body, options)).rejects.toThrow();
    fetchMock.mockResolvedValueOnce(resp(201, { id: "h1" }));
    await api.createHub("f1", "m1", body, options);
    for (const [url, init] of fetchMock.mock.calls) {
      expect(url).toBe(`${BASE}/families/f1/members/m1/hubs`);
      expect(new Headers(init.headers).get("Idempotency-Key")).toBe("stable-hub-key");
    }
  });

  it("guards Revert with its query flag and leaves plain Delete unchanged", async () => {
    fetchMock.mockResolvedValue(resp(204));
    await api.deleteHub("f1", "r:rec:0", true);
    expect(lastCall()[0]).toBe(`${BASE}/families/f1/hubs/r%3Arec%3A0?revert=true`);
    expect(lastCall()[1].method).toBe("DELETE");
    await api.deleteHub("f1", "saved-id");
    expect(lastCall()[0]).toBe(`${BASE}/families/f1/hubs/saved-id`);
    expect(lastCall()[1].method).toBe("DELETE");
  });

  it("loads the close-account preview with flat typed counts", async () => {
    const preview = { erase: [{ family_id: "f1", name: "Doe", members: 1, records: 2, documents: 3 }], shared: [] };
    fetchMock.mockResolvedValueOnce(resp(200, preview));
    expect(await api.getCloseAccountPreview()).toEqual(preview);
    const [url, init] = lastCall();
    expect(url).toBe(`${BASE}/auth/close-account/preview`);
    expect(init.method ?? "GET").toBe("GET");
    expect((init.headers as Record<string, string>).authorization).toBe("Bearer tok-A");
  });

  it("sends leave choices and accepts a 202 receipt", async () => {
    const body = { stays: "nothing" as const, take_copy: true, accept_no_owner: false, password: "password123", totp_code: "123456", new_owner_user_id: "u2" };
    const receipt = { request_id: "r1", copy_family_id: "f2", recovery_code: "quasar nimbus falcon" };
    fetchMock.mockResolvedValueOnce(resp(202, receipt));
    expect(await api.leaveFamily("f1", body)).toEqual(receipt);
    const [url, init] = lastCall();
    expect(url).toBe(`${BASE}/families/f1/leave`);
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body as string)).toEqual(body);
  });

  it("includes per-family retention and successor choices when closing", async () => {
    fetchMock.mockResolvedValueOnce(resp(202, { closed: true, request_id: "r1" }));
    await api.closeAccount("keep", { password: "password123", shared_families: [{ family_id: "f1", stays: "placeholder", accept_no_owner: false, new_owner_user_id: "u2" }] });
    expect(JSON.parse(lastCall()[1].body as string)).toEqual({ confirm: true, shared_data: "keep", password: "password123", shared_families: [{ family_id: "f1", stays: "placeholder", accept_no_owner: false, new_owner_user_id: "u2" }] });
  });

  it("returns a person deletion's 202 receipt for immediate list removal", async () => {
    fetchMock.mockResolvedValueOnce(resp(202, { request_id: "r1" }));
    expect(await api.deleteMember("f1", "m1", { password: "password123", totp_code: "123456" })).toEqual({ request_id: "r1" });
    expect(lastCall()[0]).toBe(`${BASE}/families/f1/members/m1`);
    expect(lastCall()[1].method).toBe("DELETE");
    // The re-auth rides as the DELETE's JSON body.
    expect(JSON.parse(lastCall()[1].body as string)).toEqual({ password: "password123", totp_code: "123456" });
  });

  it("accepts an older server's empty 204 member deletion", async () => {
    fetchMock.mockResolvedValueOnce(resp(204));
    expect(await api.deleteMember("f1", "m1", { password: "password123" })).toBeUndefined();
  });

  it("reads erasure status through the authenticated request endpoint", async () => {
    const receipt = {
      id: "erase-request", scope: "family", status: "accepted",
      accepted_at: "2026-10-04T12:00:00Z", completed_at: null,
    };
    fetchMock.mockResolvedValueOnce(resp(200, receipt));
    expect(await api.getErasureRequest("erase-request")).toEqual(receipt);
    const [url, init] = lastCall();
    expect(url).toBe(`${BASE}/erasure-requests/erase-request`);
    expect(init.method ?? "GET").toBe("GET");
    expect((init.headers as Record<string, string>).authorization).toBe("Bearer tok-A");
  });

  it("accepts a 202 family erasure receipt with its request id", async () => {
    const receipt = { erased: true, new_family_id: "fam_new", request_id: "erase-request" };
    fetchMock.mockResolvedValueOnce(resp(202, receipt));
    expect(await api.eraseFamily("fam", { password: "hunter2", confirm: "DELETE" })).toEqual(receipt);
    const [url, init] = lastCall();
    expect(url).toBe(`${BASE}/families/fam/erase`);
    expect(init.method).toBe("POST");
  });

  it("accepts a 202 account closure receipt with its request id", async () => {
    const receipt = {
      closed: true, shared_data: "keep", shares_revoked: 0, families_erased: 1,
      request_id: "close-request",
    };
    fetchMock.mockResolvedValueOnce(resp(202, receipt));
    expect(await api.closeAccount("keep")).toEqual(receipt);
    const [url, init] = lastCall();
    expect(url).toBe(`${BASE}/auth/close-account`);
    expect(init.method).toBe("POST");
  });

  it("GET attaches the bearer token and hits the right URL", async () => {
    fetchMock.mockResolvedValueOnce(resp(200, { id: "u1" }));
    const me = await api.me();
    expect(me).toEqual({ id: "u1" });
    const [url, init] = lastCall();
    expect(url).toBe(`${BASE}/me`);
    expect(init.method ?? "GET").toBe("GET");
    expect((init.headers as Record<string, string>).authorization).toBe("Bearer tok-A");
  });

  it("POST serialises a JSON body + sets content-type", async () => {
    fetchMock.mockResolvedValueOnce(resp(201, { id: "r1" }));
    await api.createRecord("fam", { member_id: "m1", record_type: "note", title: "Hi" });
    const [url, init] = lastCall();
    expect(url).toBe(`${BASE}/families/fam/records`);
    expect(init.method).toBe("POST");
    const headers = init.headers as Record<string, string>;
    expect(headers["content-type"]).toBe("application/json");
    expect(JSON.parse(init.body as string)).toEqual({
      member_id: "m1",
      record_type: "note",
      title: "Hi",
    });
  });

  it("a FormData body is sent as-is with NO content-type (browser sets the boundary)", async () => {
    fetchMock.mockResolvedValueOnce(resp(200, { imported: 1 }));
    await api.importMeasurements("fam", "m1", new File(["a,b"], "readings.csv"));
    const [url, init] = lastCall();
    expect(url).toBe(`${BASE}/families/fam/measurements/import`);
    expect(init.body).toBeInstanceOf(FormData);
    expect((init.headers as Record<string, string>)["content-type"]).toBeUndefined();
  });

  it("an auth:false call never attaches the token", async () => {
    fetchMock.mockResolvedValueOnce(resp(200, { demo_enabled: false }));
    await api.instanceInfo();
    const [, init] = lastCall();
    expect((init.headers as Record<string, string>).authorization).toBeUndefined();
  });

  it("uses the generated record-explanation routes and preserves explicit basic mode", async () => {
    fetchMock
      .mockResolvedValueOnce(resp(200, { available: true }))
      .mockResolvedValueOnce(resp(200, { source: null }))
      .mockResolvedValueOnce(resp(200, { id: "exp-1", state: "basic" }))
      .mockResolvedValueOnce(resp(200, { id: "exp-1", state: "basic" }));

    await api.recordExplanationCapability("fam");
    expect(lastCall()[0]).toBe(`${BASE}/families/fam/record-explanations/capability`);

    await api.recordExplanationSource("fam", { kind: "document", id: "doc-1" });
    expect(lastCall()[0]).toBe(`${BASE}/families/fam/record-explanations/sources/document/doc-1`);

    const controller = new AbortController();
    await api.createRecordExplanation("fam", {
      source: { kind: "document", id: "doc-1" },
      related_sources: [],
      block_ids: ["page:1"],
      refresh: false,
      mode: "basic",
      comparison: false,
    }, controller.signal);
    expect(lastCall()[0]).toBe(`${BASE}/families/fam/record-explanations`);
    expect(JSON.parse(lastCall()[1].body as string)).toEqual({
      source: { kind: "document", id: "doc-1" },
      related_sources: [],
      block_ids: ["page:1"],
      refresh: false,
      mode: "basic",
      comparison: false,
    });
    const postSignal = lastCall()[1].signal as AbortSignal;
    controller.abort();
    expect(postSignal.aborted).toBe(true);

    await api.getRecordExplanation("fam", "exp-1");
    expect(lastCall()[0]).toBe(`${BASE}/families/fam/record-explanations/exp-1`);
  });
});

describe("session identity", () => {
  it("advances for session boundaries and cross-tab token changes, but not refreshes", async () => {
    const before = sessionIdentity();
    await saveTokens({ access_token: "tok-B", refresh_token: "ref-B", token_type: "bearer" }, { continuesSession: true });
    expect(sessionIdentity()).toBe(before);

    await saveTokens({ access_token: "tok-C", refresh_token: "ref-C", token_type: "bearer" });
    expect(sessionIdentity()).toBe(before + 1);
    clearTokens();
    expect(sessionIdentity()).toBe(before + 2);

    localStorage.setItem("dm-session-boundary", crypto.randomUUID());
    window.dispatchEvent(new StorageEvent("storage", { key: "dm-session-boundary" }));
    expect(sessionIdentity()).toBe(before + 3);
  });

  // The measurement display units AuthProvider installs belong to one
  // account, so every boundary drops them before the next account's /me arrives.
  it("drops the previous account's measurement display units at every session boundary", async () => {
    const none = { system: null, country: null };
    setUserMeasurementPrefs("imperial", "US");
    await saveTokens({ access_token: "tok-D", refresh_token: "ref-D", token_type: "bearer" }, { continuesSession: true });
    expect(userMeasurementPrefs()).toEqual({ system: "imperial", country: "US" });

    await saveTokens({ access_token: "tok-E", refresh_token: "ref-E", token_type: "bearer" });
    expect(userMeasurementPrefs()).toEqual(none);

    setUserMeasurementPrefs("imperial", "US");
    clearTokens();
    expect(userMeasurementPrefs()).toEqual(none);

    setUserMeasurementPrefs("imperial", "US");
    localStorage.setItem("dm-session-boundary", crypto.randomUUID());
    window.dispatchEvent(new StorageEvent("storage", { key: "dm-session-boundary" }));
    expect(userMeasurementPrefs()).toEqual(none);
  });
});

describe("request(): responses", () => {
  it.each(["application/json", "text/html", undefined])("marks API errors from their response content type (%s)", async (contentType) => {
    const response = resp(422, { detail: "refused" });
    if (contentType) response.headers.set("content-type", contentType);
    else response.headers.delete("content-type");
    fetchMock.mockResolvedValueOnce(response);
    await expect(api.listRecords("fam")).rejects.toMatchObject({
      status: 422, isApiResponse: contentType === "application/json",
    });
  });

  it("does not classify an API error without response metadata as JSON", async () => {
    expect(new ApiError(422, "refused").isApiResponse).toBe(false);
  });

  it("returns undefined for 204 (no body parse)", async () => {
    fetchMock.mockResolvedValueOnce(resp(204));
    await expect(api.deleteRecord("fam", "r1")).resolves.toBeUndefined();
  });

  it("surfaces the JSON `detail` as the ApiError message", async () => {
    fetchMock.mockResolvedValueOnce(resp(400, { detail: "member not found" }));
    await expect(api.listRecords("fam")).rejects.toMatchObject({
      status: 400,
      message: "member not found",
    });
  });

  it.each([404, 422])("names the status for an HTML %s with no reason phrase", async (status) => {
    fetchMock.mockResolvedValueOnce(new Response("<html>Proxy error</html>", {
      status, statusText: "", headers: { "content-type": "text/html" },
    }));
    const error = await api.listRecords("fam").catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({ status, message: `The request failed (HTTP ${status}).`, isApiResponse: false });
  });

  it("keeps an HTML 503 with no reason phrase on the existing unreachable path", async () => {
    fetchMock.mockResolvedValueOnce(new Response("<html>Proxy error</html>", {
      status: 503, statusText: "", headers: { "content-type": "text/html" },
    }));
    const error = await api.listRecords("fam").catch((e: unknown) => e);
    expect(error).toBeInstanceOf(NetworkError);
    expect(error).toHaveProperty("message", "DossierMD isn't responding right now");
  });

  it("names the status when a JSON-labelled error body cannot be parsed", async () => {
    fetchMock.mockResolvedValueOnce(new Response("not JSON", {
      status: 500, statusText: "", headers: { "content-type": "application/json" },
    }));
    await expect(api.listRecords("fam")).rejects.toMatchObject({
      status: 500, message: "The request failed (HTTP 500).", isApiResponse: true,
    });
  });

  it("preserves a supplied HTTP reason phrase for an HTML error", async () => {
    fetchMock.mockResolvedValueOnce(new Response("<html>Proxy error</html>", {
      status: 404, statusText: "Not Found", headers: { "content-type": "text/html" },
    }));
    await expect(api.listRecords("fam")).rejects.toHaveProperty("message", "Not Found");
  });

  it("preserves an explicitly empty DossierMD JSON detail", async () => {
    fetchMock.mockResolvedValueOnce(new Response(JSON.stringify({ detail: "" }), {
      status: 400, statusText: "", headers: { "content-type": "application/json" },
    }));
    await expect(api.listRecords("fam")).rejects.toMatchObject({ message: "", detail: "", isApiResponse: true });
  });

  it("preserves a DossierMD structured sentence and machine fields without a reason phrase", async () => {
    const detail = { message: "Entry already exists", code: "duplicate_entry", entry_id: "entry-1" };
    fetchMock.mockResolvedValueOnce(new Response(JSON.stringify({ detail }), {
      status: 409, statusText: "", headers: { "content-type": "application/json" },
    }));
    await expect(api.listRecords("fam")).rejects.toMatchObject({
      status: 409, message: "Entry already exists", detail, isApiResponse: true,
    });
  });

  it.each([
    [404, "text/html"],
    [503, "application/json"],
  ] as const)("names the status for an assistant stream refusal without a reason phrase (%s)", async (status, contentType) => {
    fetchMock.mockResolvedValueOnce(new Response("<html>Proxy error</html>", {
      status, statusText: "", headers: { "content-type": contentType },
    }));
    await expect(assistantChatStream("fam", { question: "q" }, () => {})).rejects.toMatchObject({
      status, message: `The request failed (HTTP ${status}).`, isApiResponse: contentType === "application/json",
    });
  });

  // A pydantic 422's `detail` is a LIST, which used to fall
  // through to JSON.stringify — so an invalid reference range put
  // `[{"type":"value_error","loc":["body"],"msg":"Value error, low must be ≤ high",
  // "input":{"member_id":"3dbc…"}}]` straight into a toast: unreadable, and it leaked the
  // user's own member UUID into the UI.
  it("reads the sentences out of a 422 validation array", async () => {
    fetchMock.mockResolvedValue(
      resp(422, {
        detail: [
          {
            type: "value_error",
            loc: ["body"],
            msg: "Value error, low must be ≤ high",
            input: { member_id: "3dbc283e-7419-406a-a9ef-b5e60a640f5d", low: 150, high: 100 },
          },
        ],
      }),
    );
    await expect(api.listRecords("fam")).rejects.toBeInstanceOf(ApiError);
    await expect(api.listRecords("fam")).rejects.toThrow("low must be ≤ high");
  });

  it("keeps the raw payload out of the message shown to the user", async () => {
    fetchMock.mockResolvedValue(
      resp(422, {
        detail: [
          {
            msg: "Value error, value -999.0 is outside the plausible range for weight",
            input: { member_id: "3dbc283e-7419-406a-a9ef-b5e60a640f5d" },
          },
        ],
      }),
    );
    const err = (await api.listRecords("fam").catch((e: ApiError) => e)) as ApiError;
    expect(err.message).toBe("value -999.0 is outside the plausible range for weight");
    expect(err.message).not.toContain("member_id");
    expect(err.message).not.toContain("3dbc283e");
    // The structured detail is still attached for callers that want the machine fields.
    expect(err.detail).toBeInstanceOf(Array);
  });

  it("joins multiple validation errors into one sentence", async () => {
    fetchMock.mockResolvedValue(
      resp(422, { detail: [{ msg: "first problem" }, { msg: "second problem" }] }),
    );
    await expect(api.listRecords("fam")).rejects.toThrow("first problem; second problem");
  });

  it("falls back to the status text when a validation array carries no messages", async () => {
    fetchMock.mockResolvedValue(resp(422, { detail: [{ loc: ["body"] }] }));
    const err = (await api.listRecords("fam").catch((e: ApiError) => e)) as ApiError;
    expect(err.message).toBeTruthy();
    expect(err.message).not.toContain("{");
  });

  it("names the status when a validation array and reason phrase carry no message", async () => {
    const detail = [{ loc: ["body"] }];
    fetchMock.mockResolvedValueOnce(new Response(JSON.stringify({ detail }), {
      status: 422, statusText: "", headers: { "content-type": "application/json" },
    }));
    await expect(api.listRecords("fam")).rejects.toMatchObject({
      status: 422, message: "The request failed (HTTP 422).", detail, isApiResponse: true,
    });
  });

  it("remaps a 403 read-only detail to a friendly message", async () => {
    fetchMock.mockResolvedValue(resp(403, { detail: "You have read-only access to this family." }));
    await expect(api.listRecords("fam")).rejects.toMatchObject({
      status: 403,
      message: "You have view-only access to this family",
    });
  });

  it("remaps a 422 malware_detected detail to a friendly message", async () => {
    fetchMock.mockResolvedValue(resp(422, { detail: "malware_detected: Eicar-Test-Signature" }));
    await expect(api.listRecords("fam")).rejects.toMatchObject({
      status: 422,
      message: "This file failed a malware scan and was not saved.",
    });
  });

  it("remaps 409 file_scan_pending and 410 file_blocked to the frozen scan copy", async () => {
    fetchMock.mockResolvedValueOnce(resp(409, { detail: "file_scan_pending" }));
    await expect(api.listRecords("fam")).rejects.toMatchObject({
      status: 409,
      message: SCAN_PENDING_ERROR,
    });
    fetchMock.mockResolvedValueOnce(resp(410, { detail: "file_blocked" }));
    await expect(api.listRecords("fam")).rejects.toMatchObject({
      status: 410,
      message: SCAN_BLOCKED_ERROR,
    });
  });

  it("remaps a malware_scanner_unavailable detail to a friendly message", async () => {
    fetchMock.mockResolvedValue(resp(503, { detail: "malware_scanner_unavailable" }));
    await expect(api.listRecords("fam")).rejects.toMatchObject({
      message: "Couldn't scan the file for malware — please try again shortly.",
    });
  });
});

describe("request(): 401 refresh-and-retry", () => {
  it("refreshes once then retries the original call with the NEW token", async () => {
    fetchMock
      .mockResolvedValueOnce(resp(401, { detail: "expired" })) // 1: GET /me
      .mockResolvedValueOnce(
        resp(200, { access_token: "tok-B", refresh_token: "ref-B", token_type: "bearer" }),
      ) // 2: POST /auth/refresh
      .mockResolvedValueOnce(resp(200, { id: "u1" })); // 3: retried GET /me

    const me = await api.me();
    expect(me).toEqual({ id: "u1" });
    expect(fetchMock).toHaveBeenCalledTimes(3);

    const [refreshUrl] = fetchMock.mock.calls[1] as [string, RequestInit];
    expect(refreshUrl).toBe(`${BASE}/auth/refresh`);
    // The retry carries the refreshed token, and the session is still valid.
    const [, retryInit] = lastCall();
    expect((retryInit.headers as Record<string, string>).authorization).toBe("Bearer tok-B");
    expect(hasSession()).toBe(true);
  });

  it("clears the session when the refresh itself fails", async () => {
    fetchMock
      .mockResolvedValueOnce(resp(401, { detail: "expired" })) // GET /me
      .mockResolvedValueOnce(resp(401, { detail: "no" })); // refresh fails → give up
    await expect(api.me()).rejects.toMatchObject({ status: 401 });
    expect(fetchMock).toHaveBeenCalledTimes(2); // no retry
    expect(hasSession()).toBe(false); // tokens cleared
  });

  it("does NOT clear the session on a 401 from an unauthenticated call", async () => {
    // A public gate (auth:false) 401 must not log the user out.
    fetchMock.mockResolvedValueOnce(resp(401, { detail: "password_required" }));
    await expect(api.getSharedReportMeta(HANDLE)).rejects.toMatchObject({ status: 401 });
    expect(hasSession()).toBe(true);
  });
});

describe("claimSelf / archive import (duplicate + force)", () => {
  it("claimSelf posts to the member claim endpoint", async () => {
    fetchMock.mockResolvedValueOnce(resp(200, { id: "m2", is_self: true }));
    await api.claimSelf("fam1", "m2", "one-use-code");
    const [url, init] = lastCall();
    expect(url).toContain("/families/fam1/members/m2/claim-self");
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body as string)).toEqual({ grant_token: "one-use-code" });
  });

  it("importArchive passes force through and surfaces the duplicate 409 raw", async () => {
    fetchMock.mockResolvedValueOnce(
      resp(409, { detail: "archive_already_imported: first imported 2026-07-01" }),
    );
    await expect(api.importArchive("fam1", new Blob(["x"]), "a.zip")).rejects.toMatchObject({
      status: 409,
      message: expect.stringContaining("archive_already_imported"),
    });
    fetchMock.mockResolvedValueOnce(
      resp(200, { counts: { records: 1 }, created_member_ids: [], suggested_self_member_id: null }),
    );
    await api.importArchive("fam1", new Blob(["x"]), "a.zip", true);
    expect(lastCall()[0]).toContain("force=true");
  });
});

describe("uploads and the family's privacy default", () => {
  // Sending "false" for a caller that said nothing stored scan folders and setup-wizard files as
  // shared in a family that is private by default.
  it.each([[undefined, null], [true, "true"], [false, "false"]] as const)("exclude_from_processing %s is sent as %s", async (value, sent) => {
    const file = new File(["x"], "a.pdf");
    fetchMock.mockResolvedValueOnce(resp(201, []));
    await api.uploadDocument("fam", { file, member_id: "m1", document_type: "letter", exclude_from_processing: value });
    expect((lastCall()[1].body as FormData).get("exclude_from_processing")).toBe(sent);
    fetchMock.mockResolvedValueOnce(resp(201, {}));
    await api.uploadCollection("fam", { files: [file], member_id: "m1", name: "Scan", exclude_from_processing: value });
    expect((lastCall()[1].body as FormData).get("exclude_from_processing")).toBe(sent);
  });
});

describe("health-data import client (preview → commit → history)", () => {
  it("previewMeasurementImport posts multipart to the preview endpoint", async () => {
    fetchMock.mockResolvedValueOnce(resp(201, { run_id: "run-1", staged: 12 }));
    await api.previewMeasurementImport("fam", "m1", new File(["a,b"], "readings.csv"), "libreview");
    const [url, init] = lastCall();
    expect(url).toBe(`${BASE}/families/fam/measurements/import/preview`);
    expect(init.method).toBe("POST");
    expect(init.body).toBeInstanceOf(FormData);
    const fd = init.body as FormData;
    expect(fd.get("member_id")).toBe("m1");
    // The NEW endpoints take `format`; only the legacy POST /measurements/import takes `fmt`.
    expect(fd.get("format")).toBe("libreview");
    expect(fd.get("fmt")).toBeNull();
    // Provenance is derived server-side at commit — a caller never supplies a source id here,
    // which is what makes the foreign-source_id class of bug unreachable on this path.
    expect(fd.get("source_id")).toBeNull();
    // The browser must set the multipart boundary itself.
    expect((init.headers as Record<string, string>)["content-type"]).toBeUndefined();
  });

  it("previewMeasurementImport omits `format` so the server sniffs the file", async () => {
    fetchMock.mockResolvedValueOnce(resp(201, { run_id: "run-1" }));
    await api.previewMeasurementImport("fam", "m1", new File(["a,b"], "readings.csv"));
    const fd = lastCall()[1].body as FormData;
    expect(fd.get("format")).toBeNull();
    expect(fd.get("member_id")).toBe("m1");
  });

  it("commitMeasurementImport is a bodyless POST on the LONG deadline", async () => {
    const deadline = vi.spyOn(AbortSignal, "timeout");
    fetchMock.mockResolvedValueOnce(resp(200, { id: "run-1", status: "completed", created: 12 }));
    await api.commitMeasurementImport("fam", "run-1");
    const [url, init] = lastCall();
    expect(url).toBe(`${BASE}/families/fam/measurements/import/run-1/commit`);
    expect(init.method).toBe("POST");
    expect(init.body).toBeUndefined();
    // A FormData body inherits LONG_REQUEST_TIMEOUT_MS automatically (api.ts:409); a bodyless
    // POST does NOT, so committing 10,000 readings would abort at the 30 s default unless
    // timeoutMs is passed explicitly.
    expect(deadline).toHaveBeenCalledWith(5 * 60_000);
    deadline.mockRestore();
  });

  it("listImportRuns builds the member_id + limit query", async () => {
    fetchMock.mockResolvedValueOnce(resp(200, { runs: [], limits: {} }));
    await api.listImportRuns("fam", { member_id: "m1", limit: 3 });
    const [url, init] = lastCall();
    expect(url).toBe(`${BASE}/families/fam/import-runs?member_id=m1&limit=3`);
    expect(init.method ?? "GET").toBe("GET");
  });

  it("listImportRuns sends no query string when unfiltered", async () => {
    fetchMock.mockResolvedValueOnce(resp(200, { runs: [], limits: {} }));
    await api.listImportRuns("fam");
    expect(lastCall()[0]).toBe(`${BASE}/families/fam/import-runs`);
  });

  it("registerHealthSource is gone — a file import creates its own source server-side", async () => {
    expect("registerHealthSource" in api).toBe(false);
  });
});

// A create retried after a lost response used to be a second row — the server keys
// only by the Idempotency-Key header, and the web never sent one.
describe("Idempotency-Key on creates", () => {
  const KEY = "k-0123456789abcdef";
  const opts = { idempotencyKey: KEY };
  const doc = new File(["x"], "a.pdf");
  const cases: [string, () => Promise<unknown>][] = [
    // quick-log (offline-queue) kinds
    ["createMeasurement", () => api.createMeasurement("fam", { member_id: "m1" }, opts)],
    ["createDose", () => api.createDose("fam", { member_id: "m1" } as never, opts)],
    ["createSleep", () => api.createSleep("fam", { member_id: "m1" }, opts)],
    ["logSupplement", () => api.logSupplement("fam", "s1", {}, opts)],
    ["recordSupplyStock", () => api.recordSupplyStock("fam", "s1", { kind: "refill", quantity: 30 }, opts)],
    ["logWorkout", () => api.logWorkout("fam", { member_id: "m1" }, opts)],
    ["logFood", () => api.logFood("fam", { member_id: "m1" }, opts)],
    ["logMealPreset", () => api.logMealPreset("fam", "p1", { member_id: "m1", logged_on: "2026-09-23" }, opts)],
    ["createCheckin", () => api.createCheckin("fam", { member_id: "m1" } as never, opts)],
    ["createStandTest", () => api.createStandTest("fam", { member_id: "m1" } as never, opts)],
    ["createEpisode", () => api.createEpisode("fam", { member_id: "m1" }, opts)],
    ["createNewbornLog", () => api.createNewbornLog("fam", { member_id: "m1" }, opts)],
    ["createPregnancyLog", () => api.createPregnancyLog("fam", { pregnancy_id: "p1" }, opts)],
    ["logCycle", () => api.logCycle("fam", { member_id: "m1" }, opts)],
    [
      "logIntimacy",
      () => api.logIntimacy("fam", { member_id: "m1", logged_on: "2026-09-23", sexual_activity: "protected" }, opts),
    ],
    ["createCareProvider", () => api.createCareProvider("fam", {} as never, opts)],
    ["createInsurancePolicy", () => api.createInsurancePolicy("fam", {} as never, opts)],
    ["createInsuranceClaim", () => api.createInsuranceClaim("fam", {} as never, opts)],
    ["createMedicalExpense", () => api.createMedicalExpense("fam", {} as never, opts)],
    ["createGeneticVariant", () => api.createGeneticVariant("fam", {} as never, opts)],
    ["createPregnancy", () => api.createPregnancy("fam", {} as never, opts)],
    ["createAnnotation", () => api.createAnnotation("fam", {} as never, opts)],
    ["createCustomFood", () => api.createCustomFood("fam", {} as never, opts)],
    ["createMealPreset", () => api.createMealPreset("fam", {} as never, opts)],
    ["createCustomExercise", () => api.createCustomExercise("fam", {} as never, opts)],
    ["createRoutine", () => api.createRoutine("fam", {} as never, opts)],
    ["createPlan", () => api.createPlan("fam", {} as never, opts)],
    ["createCustomSupplement", () => api.createCustomSupplement("fam", {} as never, opts)],
    ["createReportTemplate", () => api.createReportTemplate("fam", {} as never, opts)],
    ["copyRoutine", () => api.copyRoutine("family", "connection", "routine", opts)],
    // form creates
    ["createMember", () => api.createMember("fam", { display_name: "Ann" }, opts)],
    ["createRecord", () => api.createRecord("fam", { member_id: "m1", record_type: "note", title: "t" }, opts)],
    ["addSupplement", () => api.addSupplement("fam", { member_id: "m1", name: "D3" }, opts)],
    ["createEvent", () => api.createEvent("fam", { title: "x" }, opts)],
    ["resolveEvent", () => api.resolveEvent("fam", "e1", "completed", "2026-09-01", opts)],
    ["createImmunization", () => api.createImmunization("fam", { member_id: "m1" }, opts)],
    [
      "uploadDocument",
      () => api.uploadDocument("fam", { file: doc, member_id: "m1", document_type: "other" as never }, opts),
    ],
    ["submitIntake", () => api.submitIntake("fam", "m1", {} as never, opts)],
    ["applyVoiceIntent", () => api.applyVoiceIntent("fam", {} as never, opts)],
    [
      "createRelationship",
      () => api.createRelationship("fam", { from_member_id: "a", to_member_id: "b", relation_type: "parent" }, opts),
    ],
    ["createTreatmentCycle", () => api.createTreatmentCycle("fam", { member_id: "m1" }, opts)],
    ["createLabPanel", () => api.createLabPanel("fam", { member_id: "m1" }, opts)],
    ["inviteMember", () => api.inviteMember("fam", { email: "a@b.c" }, opts)],
    ["createReportSchedule", () => api.createReportSchedule("fam", { template_id: "t1", recipient_email: "recipient@example.com", cadence: "weekly" }, opts)],
  ];

  it.each(cases)("%s sends the key", async (_name, call) => {
    fetchMock.mockResolvedValueOnce(resp(201, { id: "x" }));
    await call();
    expect((lastCall()[1].headers as Record<string, string>)["idempotency-key"]).toBe(KEY);
  });

  it("names the acting family on every connection action", async () => {
    // One login can belong to both sides of a connection; the server refuses a call that does not say which.
    const calls: [() => Promise<unknown>, string][] = [
      [() => api.listSharedRoutines("fam", "c"), "/shared-routines"],
      [() => api.copyRoutine("fam", "c", "r"), "/copy-routine"],
      [() => api.listAvailableBreakGlass("fam", "c"), "/break-glass-grants"],
      [() => api.listBreakGlassOutgoing("fam", "c"), "/break-glass"],
      [() => api.requestBreakGlass("fam", "c", { member_id: "m" }), "/break-glass"],
      [() => api.reissueBreakGlass("fam", "c", "r"), "/break-glass/r/reissue"],
    ];
    for (const [call, path] of calls) {
      fetchMock.mockResolvedValueOnce(resp(200, {}));
      await call();
      expect(String(lastCall()[0])).toMatch(new RegExp(`/connections/c${path}\\?family_id=fam$`));
    }
  });

  it("sends a public intake key with its password and no session authorization", async () => {
    fetchMock.mockResolvedValueOnce(resp(200, {ok: true}));
    await api.submitSharedIntake(HANDLE, {}, "password", opts);
    const headers = new Headers(lastCall()[1].headers);
    expect(headers.get("Idempotency-Key")).toBe(KEY);
    expect(headers.get("X-Share-Password")).toBe("password");
    expect(headers.has("Authorization")).toBe(false);
  });

  it("sends no key when the caller has none", async () => {
    fetchMock.mockResolvedValueOnce(resp(201, { id: "x" }));
    await api.createMeasurement("fam", { member_id: "m1" });
    expect((lastCall()[1].headers as Record<string, string>)["idempotency-key"]).toBeUndefined();
  });

  it("a re-send after a 401 refresh carries the SAME key", async () => {
    fetchMock
      .mockResolvedValueOnce(resp(401, { detail: "expired" })) // the create
      .mockResolvedValueOnce(resp(200, { access_token: "tok-B", refresh_token: "ref-B", token_type: "bearer" }))
      .mockResolvedValueOnce(resp(201, { id: "r1" })); // the re-send
    await api.createRecord("fam", { member_id: "m1", record_type: "note", title: "t" }, opts);
    const [first, , resend] = fetchMock.mock.calls as [string, RequestInit][];
    expect((first[1].headers as Record<string, string>)["idempotency-key"]).toBe(KEY);
    expect((resend[1].headers as Record<string, string>)["idempotency-key"]).toBe(KEY);
    expect((resend[1].headers as Record<string, string>).authorization).toBe("Bearer tok-B");
  });
});

// An avatar is a raw download, which inherited the 5-minute upload budget — a page of
// avatars on a dead network held their spinners for five minutes.
describe("getMemberPhoto", () => {
  it("is bounded by the ordinary request deadline", async () => {
    const deadline = vi.spyOn(AbortSignal, "timeout");
    fetchMock.mockResolvedValueOnce({
      ...resp(200),
      blob: async () => new Blob(["img"]),
    } as unknown as Response);
    await api.getMemberPhoto("fam", "m1");
    expect(deadline).toHaveBeenCalledWith(REQUEST_TIMEOUT_MS);
    expect(deadline).not.toHaveBeenCalledWith(5 * 60_000);
    deadline.mockRestore();
  });
});

// The catalogue typeaheads could not be cancelled, so every keystroke's read
// ran to the 30 s deadline and a stale answer could land over a newer one.
/** A fetch that never answers until its signal aborts. */
const hanging = (_url: string, init?: RequestInit) =>
  new Promise<Response>((_, reject) =>
    init?.signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError"))),
  );

describe("history pages and catalogue scope ride the response headers", () => {
  it("sends limit and cursor with the filters and reads X-Next-Cursor", async () => {
    const page = resp(200, [{ id: "a" }]);
    page.headers.set("X-Next-Cursor", "older-1");
    fetchMock.mockResolvedValueOnce(page);
    const first = await api.listEpisodes("fam", { member_id: "m1", start: "2026-01-01" });
    expect(first).toEqual({ items: [{ id: "a" }], nextCursor: "older-1" });
    const url = new URL(String(fetchMock.mock.calls[0][0]), "http://x");
    expect(url.pathname.endsWith("/families/fam/episodes")).toBe(true);
    expect(url.searchParams.get("member_id")).toBe("m1");
    expect(url.searchParams.get("start")).toBe("2026-01-01");
    expect(url.searchParams.get("limit")).toBe("500");
    expect(url.searchParams.get("cursor")).toBeNull();

    fetchMock.mockResolvedValueOnce(resp(200, []));
    const last = await api.listEpisodes("fam", { member_id: "m1", start: "2026-01-01" }, { cursor: "older-1", limit: 100 });
    expect(last).toEqual({ items: [], nextCursor: null });
    const next = new URL(String(fetchMock.mock.calls[1][0]), "http://x");
    expect(next.searchParams.get("cursor")).toBe("older-1");
    expect(next.searchParams.get("limit")).toBe("100");
    expect(next.searchParams.get("member_id")).toBe("m1");
  });

  it("treats an absent or empty header as the last page", async () => {
    const page = resp(200, [{ id: "a" }]);
    page.headers.set("X-Next-Cursor", "");
    fetchMock.mockResolvedValueOnce(page);
    expect((await api.listWorkouts("fam", "m1", "2026-01-01")).nextCursor).toBeNull();
  });

  it("reads X-Catalogue-Scope; an unknown value names no scope", async () => {
    const short = resp(200, [{ id: "f1" }]);
    short.headers.set("X-Catalogue-Scope", "suggestions");
    fetchMock.mockResolvedValueOnce(short);
    expect(await api.searchFoodCatalog("fam", "oa")).toEqual({ items: [{ id: "f1" }], scope: "suggestions" });
    const odd = resp(200, []);
    odd.headers.set("X-Catalogue-Scope", "everything");
    fetchMock.mockResolvedValueOnce(odd);
    expect((await api.searchExerciseCatalog("fam", "squat")).scope).toBeNull();
  });

  it("keeps a 422 history refusal a typed answer, not an outage", async () => {
    fetchMock.mockResolvedValueOnce(resp(422, { detail: { code: "invalid_history_cursor", message: "This list changed. Reload it from the start." } }));
    const err = await api.listLabPanels("fam", "m1", { cursor: "stale" }).catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect((err as ApiError).status).toBe(422);
    expect(renderHook(() => useOffline()).result.current).toBe(false);
  });
});

it("remembers a list that came back without its private entries, until it comes back whole", async () => {
  const short = resp(200, []);
  short.headers.set(PRIVATE_OMITTED_HEADER, "1");
  fetchMock.mockResolvedValueOnce(short);
  await api.listLabPanels("fam", "m1");
  expect(hasPrivateOmitted(["lab-panels"], "m1")).toBe(true);
  fetchMock.mockResolvedValueOnce(resp(200, []));
  await api.listLabPanels("fam", "m1");
  expect(hasPrivateOmitted(["lab-panels"], "m1")).toBe(false);
});

describe("catalogue searches take the caller's signal", () => {

  it.each([
    ["featureFlags", (s: AbortSignal) => api.featureFlags("family B", s)],
    ["searchFoodCatalog", (s: AbortSignal) => api.searchFoodCatalog("fam", "oat", s)],
    ["searchSupplementCatalog", (s: AbortSignal) => api.searchSupplementCatalog("fam", "vit", undefined, s)],
    ["searchExerciseCatalog", (s: AbortSignal) => api.searchExerciseCatalog("fam", "squat", { signal: s })],
    ["search", (s: AbortSignal) => api.search("fam", "fixture", true, s)],
    ["listSupplements", (s: AbortSignal) => api.listSupplements("fam", { member_id: "m1", include_inactive: true }, s)],
  ])("%s: a cancelled search rejects as a cancellation, not an outage", async (_name, search) => {
    fetchMock.mockImplementation(hanging);
    const ctrl = new AbortController();
    const call = search(ctrl.signal).catch((e: unknown) => e);
    ctrl.abort();
    const err = await call;
    expect((err as DOMException).name).toBe("AbortError");
    expect(renderHook(() => useOffline()).result.current).toBe(false);
  });

  it("does not dispatch a search whose caller already cancelled", async () => {
    const ctrl = new AbortController();
    ctrl.abort();
    await expect(api.searchFoodCatalog("fam", "oat", ctrl.signal)).rejects.toMatchObject({ name: "AbortError" });
    expect(fetchMock).not.toHaveBeenCalled();
    expect(renderHook(() => useOffline()).result.current).toBe(false);
  });

  // Closing a document mid-download aborts the body stream; that is a cancellation too.
  it("downloadDocument: a cancelled body read rejects as a cancellation, not an outage", async () => {
    fetchMock.mockImplementation(async (_url: string, init?: RequestInit) => ({
      ...resp(200),
      blob: () => hanging("", init),
    }));
    const ctrl = new AbortController();
    const call = api.downloadDocument("fam", "doc", ctrl.signal).catch((e: unknown) => e);
    await new Promise((r) => setTimeout(r, 0));
    ctrl.abort();
    const err = await call;
    expect((err as DOMException).name).toBe("AbortError");
    expect(renderHook(() => useOffline()).result.current).toBe(false);
  });
});

// A write aborted by the request deadline may already have committed server-side, so
// "You may be offline" misled people into retrying something that went through. Twin: Android
// `FormWriteState` UNCONFIRMED_WRITE_MESSAGE / iOS `unconfirmedWriteMessage`.
describe("a request that hits the deadline", () => {
  /** Stand the deadline in with a controller the test fires by hand. */
  function fakeDeadline() {
    const ctrl = new AbortController();
    const spy = vi.spyOn(AbortSignal, "timeout").mockImplementation(() => ctrl.signal);
    return { fire: () => ctrl.abort(), restore: () => spy.mockRestore() };
  }

  it("aTimedOutWriteSaysItsOutcomeIsUnknown", async () => {
    const deadline = fakeDeadline();
    fetchMock.mockImplementation(hanging);
    const call = api.createEvent("fam", { title: "x" }).catch((e: unknown) => e);
    deadline.fire();
    const err = await call;
    deadline.restore();
    expect(err instanceof NetworkError).toBe(true);
    expect((err as Error).message).toBe(UNCONFIRMED_WRITE_MESSAGE);
    // Still a NetworkError: the banner and the session rules are unchanged.
    expect(renderHook(() => useOffline()).result.current).toBe(true);
  });

  it("aTimedOutReadStillSaysYouMayBeOffline", async () => {
    const deadline = fakeDeadline();
    fetchMock.mockImplementation(hanging);
    const call = api.me().catch((e: unknown) => e);
    deadline.fire();
    const err = await call;
    deadline.restore();
    expect(err instanceof NetworkError).toBe(true);
    expect((err as Error).message).toBe("Can't reach DossierMD. You may be offline.");
  });

  it("a write the network refused outright is not called unconfirmed", async () => {
    fetchMock.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    const err = await api.createEvent("fam", { title: "x" }).catch((e: unknown) => e);
    expect(err instanceof NetworkError).toBe(true);
    expect((err as Error).message).toBe("Can't reach DossierMD. You may be offline.");
  });

  // A timed-out sign-in stored no tokens and a POST read wrote nothing, so there is nothing to
  // check: the sign-in form must keep saying "Can't reach", as Android `signInTimedOut` does.
  it.each([
    ["opaqueLoginFinish", () => api.opaqueLoginFinish({ ceremony_id: "ceremony", ke3: "proof" })],
    ["twofaVerify", () => api.twofaVerify("ch", "123456")],
    ["passkeyLoginBegin", () => api.passkeyLoginBegin("a@b.c")],
    ["passkeyLoginComplete", () => api.passkeyLoginComplete({ handle: "h", credential: {} })],
    ["passkeyFactorBegin", () => api.passkeyFactorBegin({ challenge: "ch" })],
    ["passkeyFactorComplete", () => api.passkeyFactorComplete({ challenge: "ch", handle: "h", credential: {} })],
    ["demoSession", () => api.demoSession()],
    ["estimateFood", () => api.estimateFood("fam", { member_id: "m", description: "oats" })],
  ])("%s: a timed-out POST with nothing to check still says you may be offline", async (_n, call) => {
    // Demo intent is allowed only from a confirmed signed-out browser.
    if (_n === "demoSession") clearTokens();
    const deadline = fakeDeadline();
    fetchMock.mockImplementation(hanging);
    const pending = call().catch((e: unknown) => e);
    await new Promise((r) => setTimeout(r, 0));
    deadline.fire();
    const err = await pending;
    deadline.restore();
    expect(err instanceof NetworkError).toBe(true);
    expect((err as Error).message).toBe("Can't reach DossierMD. You may be offline.");
  });

  // The headers came back 2xx, so the write committed; only its body read hit the deadline.
  it("aWriteWhoseBodyReadHitsTheDeadlineSaysItsOutcomeIsUnknown", async () => {
    const deadline = fakeDeadline();
    fetchMock.mockImplementation(async (_url: string, init?: RequestInit) => ({
      ...resp(201),
      json: () => hanging("", init),
    }));
    const call = api.createEvent("fam", { title: "x" }).catch((e: unknown) => e);
    await new Promise((r) => setTimeout(r, 0));
    deadline.fire();
    const err = await call;
    deadline.restore();
    expect(err instanceof NetworkError).toBe(true);
    expect((err as Error).message).toBe(UNCONFIRMED_WRITE_MESSAGE);
  });
});

describe("two-factor total deadlines", () => {
  afterEach(() => { vi.useRealTimers(); });

  it.each([
    // Enable/disable replace the session under the credential-change lock;
    // their publication is pinned in "factor changes publish the nested session" below.
    ["setup", () => api.twofaSetup({ current_password: "password" }), 20_000, UNCONFIRMED_WRITE_MESSAGE],
    ["status", () => api.twofaStatus({ timeoutMs: 4_000 }), 4_000, "Can't reach DossierMD. You may be offline."],
  ] as const)("%s expires while refresh is pending and never retries after refresh completes", async (_name, call, budget, message) => {
    let releaseRefresh!: (response: Response) => void;
    fetchMock.mockImplementation((url: string) => url.endsWith("/auth/refresh")
      ? new Promise<Response>((resolve) => { releaseRefresh = resolve; })
      : Promise.resolve(resp(401, { detail: "expired token" })));
    vi.useFakeTimers();
    const pending = call().catch((error: unknown) => error);
    await vi.advanceTimersByTimeAsync(0);
    expect(releaseRefresh).toBeTypeOf("function");
    await vi.advanceTimersByTimeAsync(budget);
    const error = await pending;
    expect(error).toBeInstanceOf(NetworkError);
    expect((error as Error).message).toBe(message);
    expect((fetchMock.mock.calls[0][1] as RequestInit).signal?.aborted).toBe(true);
    expect(renderHook(() => useOffline()).result.current).toBe(true);
    expect(hasSession()).toBe(true);
    releaseRefresh(resp(200, { access_token: "tok-B", refresh_token: "ref-B", token_type: "bearer" }));
    await vi.advanceTimersByTimeAsync(0);
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  // Enable replaces the session under the credential-change lock, like a password
  // change: a 401 is not refreshed-and-resent (one POST), and another caller refreshes after it.
  it("never refreshes and resends a factor change", async () => {
    fetchMock.mockImplementation((url: string) => url.endsWith("/auth/refresh")
      ? Promise.resolve(resp(200, { access_token: "tok-B", refresh_token: "ref-B", token_type: "bearer" }))
      : Promise.resolve(resp(401, { detail: "expired token" })));
    const enable = await api.twofaEnable({ code: "123456", current_password: "password" }).catch((error: unknown) => error);
    expect(enable instanceof Error || enable instanceof DOMException).toBe(true); // never a success
    expect(fetchMock.mock.calls.filter(([url]) => url.endsWith("/auth/2fa/enable"))).toHaveLength(1);
  });

  it("a stalled enable body ends at the 20-second budget as outcome-unknown and publishes nothing", async () => {
    let resolveBody!: (body: unknown) => void;
    fetchMock.mockImplementationOnce(() => Promise.resolve({ ...resp(200), json: () => new Promise((resolve) => { resolveBody = resolve; }) }));
    const before = storedSession();
    vi.useFakeTimers();
    const enable = api.twofaEnable({ code: "123456", current_password: "password" }).catch((error: unknown) => error);
    await vi.advanceTimersByTimeAsync(20_000);
    const error = await enable;
    expect(error).toBeInstanceOf(NetworkError);
    expect((fetchMock.mock.calls[0][1] as RequestInit).signal?.aborted).toBe(true);
    resolveBody({ recovery_codes: ["too-late"] });
    await vi.advanceTimersByTimeAsync(0);
    expect(paths()).toEqual(["/auth/2fa/enable", "/auth/refresh"]);
    expect(storedSession()).toEqual(before);
  });
});

// Every custom series shares metric_type=other, so without the filter a denser sibling (water,
// logged several times a day) crowds a lone mood reading out of "the newest 50", and a raw or
// summary read of one custom series decrypts every custom reading the person ever logged.
describe("measurement reads narrow to one custom series", () => {
  beforeEach(() => setUserTimeZone("UTC"));
  afterEach(() => setUserTimeZone(undefined));
  it("listMeasurements sends custom_metric", async () => {
    fetchMock.mockResolvedValueOnce(resp(200, []));
    await api.listMeasurements("fam", {
      member_id: "m1",
      metric_type: "other",
      custom_metric: "mood",
      limit: 50,
    });
    expect(lastCall()[0]).toBe(
      `${BASE}/families/fam/measurements?tz=UTC&member_id=m1&metric_type=other&custom_metric=mood&limit=50`,
    );
  });

  it("getMeasurementsSummary sends custom_metric", async () => {
    fetchMock.mockResolvedValueOnce(resp(200, []));
    await api.getMeasurementsSummary("fam", {
      member_id: "m1",
      metric_type: "other",
      custom_metric: "mood",
      start: "2026-06-01",
    });
    expect(lastCall()[0]).toBe(
      `${BASE}/families/fam/measurements/summary?tz=UTC&start=2026-06-01T00%3A00%3A00.000Z&member_id=m1&metric_type=other&custom_metric=mood`,
    );
  });

  it("a standard metric's read carries no custom_metric", async () => {
    fetchMock.mockResolvedValueOnce(resp(200, []));
    await api.listMeasurements("fam", { member_id: "m1", metric_type: "weight", limit: 50 });
    expect(lastCall()[0]).toBe(
      `${BASE}/families/fam/measurements?tz=UTC&member_id=m1&metric_type=weight&limit=50`,
    );
  });
});

it("sends saved-question indices and continues opaque cursor pages with abort signals", async () => {
  fetchMock.mockResolvedValue(resp(200, { items: [], next_cursor: "next" }));
  const controller = new AbortController();
  await api.saveRecordExplanationQuestions("fam", "exp", [1, 3], controller.signal);
  expect(lastCall()[0]).toBe(`${BASE}/families/fam/record-explanations/exp/saved-questions`);
  expect(lastCall()[1].method).toBe("PUT");
  expect(JSON.parse(lastCall()[1].body as string)).toEqual({ indices: [1, 3] });
  await api.listSavedRecordExplanationQuestions("fam", "person", "opaque+/=", controller.signal);
  expect(lastCall()[0]).toBe(`${BASE}/families/fam/record-explanations/saved-questions?member_id=person&cursor=opaque%2B%2F%3D`);
  const signal = lastCall()[1].signal!;
  controller.abort();
  expect(signal.aborted).toBe(true);
});

describe("email in client (address, senders, inbox)", () => {
  it.each([
    ["address", () => api.getInboundAddress(), "/me/inbound-address", { enabled: false }],
    ["senders", () => api.listTrustedSenders(), "/me/trusted-senders", []],
    ["list", () => api.listInbox("fam"), "/families/fam/inbox", []],
    ["counts", () => api.inboxCounts("fam"), "/families/fam/inbox/counts", { ready: 1, held: 0, failed: 0, processing: 0 }],
    ["detail", () => api.getInboxItem("fam", "i1"), "/families/fam/inbox/i1", { id: "i1" }],
  ] as const)("reads %s using authenticated GET", async (_name, call, path, result) => {
    fetchMock.mockResolvedValueOnce(resp(200, result));
    await expect(call()).resolves.toEqual(result);
    const [url, init] = lastCall();
    expect(url).toBe(`${BASE}${path}`);
    expect(init.method).toBe("GET");
    expect((init.headers as Record<string, string>).authorization).toBe("Bearer tok-A");
  });

  it("discards, retries and accepts with trust off by default", async () => {
    fetchMock
      .mockResolvedValueOnce(resp(204))
      .mockResolvedValueOnce(resp(200, { id: "i1" }))
      .mockResolvedValueOnce(resp(200, { id: "i1" }));
    await expect(api.discardInboxItem("fam", "i1")).resolves.toBeUndefined();
    expect(lastCall()[0]).toBe(`${BASE}/families/fam/inbox/i1/discard`);
    expect(lastCall()[1].method).toBe("POST");
    await api.retryInboxItem("fam", "i1");
    expect(lastCall()[0]).toBe(`${BASE}/families/fam/inbox/i1/retry`);
    expect(lastCall()[1].method).toBe("POST");
    await api.acceptInboxItem("fam", "i1");
    expect(JSON.parse(lastCall()[1].body as string)).toEqual({ always_trust: false });
  });

  it("keeps missing detail and unavailable detail distinct", async () => {
    fetchMock.mockResolvedValueOnce(resp(404, { detail: "Not found" }));
    await expect(api.getInboxItem("fam", "i1")).rejects.toBeInstanceOf(ApiError);
    fetchMock.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    await expect(api.getInboxItem("fam", "i1")).rejects.toBeInstanceOf(NetworkError);
    expect(hasSession()).toBe(true);
  });

  it("keeps filing refusal distinct from an unknown outcome", async () => {
    const body = { member_id: "m", keep_email: true, private: false };
    fetchMock.mockResolvedValueOnce(resp(422, { detail: "password_incorrect" }));
    const refused = await api.fileInboxItem("fam", "i1", body).catch((e: unknown) => e);
    expect(refused).toMatchObject({ status: 422, message: "password_incorrect" });
    expect(outcomeUnknown(refused)).toBe(false);
    fetchMock.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    const lost = await api.fileInboxItem("fam", "i1", body).catch((e: unknown) => e);
    expect(lost).toBeInstanceOf(NetworkError);
    expect(outcomeUnknown(lost)).toBe(true);
    expect(hasSession()).toBe(true);
  });

  it("waits the long server-work deadline when filing an Inbox item", async () => {
    const deadline = vi.spyOn(AbortSignal, "timeout");
    try {
      fetchMock.mockResolvedValueOnce(resp(503, { detail: "malware_scanner_unavailable" }));
      await expect(api.fileInboxItem("fam", "i1", {
        member_id: "m", keep_email: true, private: false,
      })).rejects.toMatchObject({ status: 503, message: "Couldn't scan the file for malware — please try again shortly." });
      expect(deadline).toHaveBeenCalledWith(LONG_REQUEST_TIMEOUT_MS);
    } finally { deadline.mockRestore(); }
  });

  it("waits the long server-work deadline for a meal estimate", async () => {
    // A vision model on CPU takes ~40 s per photo; the 30 s read deadline gave up first.
    const deadline = vi.spyOn(AbortSignal, "timeout");
    try {
      fetchMock.mockResolvedValueOnce(resp(200, { items: [], ai_disclosure: "" }));
      await api.estimateFood("fam", { member_id: "m", meal_photo_id: "p" });
      expect(deadline).toHaveBeenLastCalledWith(LONG_REQUEST_TIMEOUT_MS);
    } finally { deadline.mockRestore(); }
  });

  it("waits the long server-work deadline for private attachment preview", async () => {
    const deadline = vi.spyOn(AbortSignal, "timeout");
    try {
      fetchMock.mockResolvedValueOnce(resp(503, { detail: "malware_scanner_unavailable" }));
      await expect(api.downloadInboxPart("fam", "i1", "2")).rejects.toMatchObject({
        status: 503, message: "Couldn't scan the file for malware — please try again shortly.",
      });
      expect(deadline).toHaveBeenCalledWith(LONG_REQUEST_TIMEOUT_MS);
    } finally { deadline.mockRestore(); }
  });

  it("keeps a timed-out filing unconfirmed using the house copy", async () => {
    const deadline = new AbortController();
    const spy = vi.spyOn(AbortSignal, "timeout").mockImplementation(() => deadline.signal);
    try {
      fetchMock.mockImplementation(hanging);
      const pending = api.fileInboxItem("fam", "i1", {
        member_id: "m", keep_email: true, private: false,
      }).catch((e: unknown) => e);
      deadline.abort();
      const error = await pending;
      expect(error).toBeInstanceOf(NetworkError);
      expect(error).toMatchObject({ message: UNCONFIRMED_WRITE_MESSAGE });
      expect(outcomeUnknown(error)).toBe(true);
    } finally {
      spy.mockRestore();
    }
  });

  it("encodes the part id and preserves cancellation through its body read", async () => {
    fetchMock.mockImplementation(async (_url: string, init?: RequestInit) => ({
      ...resp(200),
      blob: () => hanging("", init),
    }));
    const controller = new AbortController();
    const pending = api.downloadInboxPart("fam", "i1", "2/a b", controller.signal)
      .catch((e: unknown) => e);
    await new Promise((r) => setTimeout(r, 0));
    expect(lastCall()[0]).toBe(`${BASE}/families/fam/inbox/i1/parts/2%2Fa%20b`);
    controller.abort();
    expect(await pending).toMatchObject({ name: "AbortError" });
    expect(renderHook(() => useOffline()).result.current).toBe(false);
  });

  it("reports a broken part body stream as a retryable network failure", async () => {
    fetchMock.mockResolvedValueOnce({
      ...resp(200),
      blob: async () => { throw new TypeError("Failed to fetch"); },
    } as unknown as Response);
    await expect(api.downloadInboxPart("fam", "i1", "2")).rejects.toBeInstanceOf(NetworkError);
    expect(renderHook(() => useOffline()).result.current).toBe(true);
    expect(hasSession()).toBe(true);
  });

  it("confirms a sender WITHOUT the bearer token (opened from an email on any device)", async () => {
    fetchMock.mockResolvedValueOnce(resp(200, { confirmed: true }));
    await expect(api.verifyTrustedSender(HANDLE)).resolves.toEqual({ confirmed: true });
    const [url, init] = lastCall();
    expect(url).toBe(`${BASE}/capabilities/sender_confirmation/confirm`);
    expect(init.method).toBe("POST");
    expect((init.headers as Record<string, string>).authorization).toBeUndefined();
    expect((init.headers as Record<string, string>)["X-Capability-Handle"]).toBe(HANDLE);
    expect(JSON.parse(init.body as string)).toEqual({});
  });

  it("drives the address and sender endpoints", async () => {
    fetchMock
      .mockResolvedValueOnce(resp(200, { enabled: true, address: "a-x@in.example" }))
      .mockResolvedValueOnce(resp(201, { id: "s1" }))
      .mockResolvedValueOnce(resp(204));
    const consentBody = { action: "rotate" as const, previous_address_id: "address-a", processor_consent: { accepted: true, version: "v1", fingerprint: "a".repeat(64) } };
    await api.updateInboundAddress(consentBody);
    expect(lastCall()[0]).toBe(`${BASE}/me/inbound-address`);
    expect(JSON.parse(lastCall()[1].body as string)).toEqual(consentBody);
    await api.addTrustedSender("lab@clinic.example");
    expect(lastCall()[0]).toBe(`${BASE}/me/trusted-senders`);
    expect(JSON.parse(lastCall()[1].body as string)).toEqual({ address: "lab@clinic.example" });
    await api.removeTrustedSender("s1");
    expect(lastCall()[0]).toBe(`${BASE}/me/trusted-senders/s1`);
    expect(lastCall()[1].method).toBe("DELETE");
  });

  it("files, accepts and previews an inbox item on the family-scoped routes", async () => {
    const body = {
      member_id: "m1",
      keep_email: true,
      private: false,
      parts: [],
      appointments: [],
    };
    fetchMock
      .mockResolvedValueOnce(resp(200, { collection_id: "c1", document_ids: [], event_ids: [] }))
      .mockResolvedValueOnce(resp(200, { id: "i1" }))
      .mockResolvedValueOnce({ ...resp(200), blob: async () => new Blob(["pdf"]) } as unknown as Response);
    await api.fileInboxItem("fam", "i1", body);
    expect(lastCall()[0]).toBe(`${BASE}/families/fam/inbox/i1/file`);
    expect(JSON.parse(lastCall()[1].body as string)).toEqual(body);
    await api.acceptInboxItem("fam", "i1", true);
    expect(lastCall()[0]).toBe(`${BASE}/families/fam/inbox/i1/accept`);
    expect(JSON.parse(lastCall()[1].body as string)).toEqual({ always_trust: true });
    const blob = await api.downloadInboxPart("fam", "i1", "2.1");
    expect(lastCall()[0]).toBe(`${BASE}/families/fam/inbox/i1/parts/2.1`);
    expect(await blob.text()).toBe("pdf");
  });
});

describe("canonical summary transport", () => {
  it("summary_request_serializes_bands_and_declared_unit", async () => {
    fetchMock.mockResolvedValueOnce(resp(200, []));
    await api.getMeasurementsSummary("f1", {member_id: "m1", metric_type: "blood_glucose", start: "2026-10-02T23:00:00Z", end: "2026-10-16T23:00:00Z", bands: [3,3.9,10,13.9], threshold_unit: "mmol/L"});
    const url = new URL(lastCall()[0], "http://localhost");
    expect(url.searchParams.get("bands")).toBe("3,3.9,10,13.9");
    expect(url.searchParams.get("threshold_unit")).toBe("mmol/L");
    expect(url.searchParams.has("thresholds")).toBe(false);
  });
  it.each([409,422])("measurement refusal %i preserves the session", async status => {
    fetchMock.mockResolvedValueOnce(resp(status, {detail: {code: status===409 ? "measurement_data_unreadable" : "measurement_threshold_unit_invalid"}}));
    await expect(api.getMeasurementsSummary("f1", {})).rejects.toBeInstanceOf(ApiError);
    expect(hasSession()).toBe(true);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});

it("legacy_summary_subset_and_nullable_full_summary_decode", async () => {
  fetchMock.mockResolvedValueOnce(resp(200, [{metric_type:"blood_glucose",custom_metric:null,n:5}]));
  const legacy = await api.getMeasurementsSummary("f1", {});
  expect(legacy[0].n).toBe(5);
  fetchMock.mockResolvedValueOnce(resp(200, [{metric_type:"blood_glucose",n:0,n_total:1,excluded_unconvertible:1,mean:null,min:null,max:null,unavailable_reason:"no_convertible_values"}]));
  const excluded = await api.getMeasurementsSummary("f1", {});
  expect(excluded[0].mean).toBeNull();
  expect(excluded[0].excluded_unconvertible).toBe(1);
  expect(excluded[0].unavailable_reason).toBe("no_convertible_values");
});

it("serializes an explicitly blank dimensionless threshold unit", async () => {
  fetchMock.mockResolvedValueOnce(resp(200, []));
  await api.getMeasurementsSummary("f1", {metric_type:"inr",bands:[2,3],threshold_unit:""});
  const url = new URL(lastCall()[0], "http://localhost");
  expect(url.searchParams.has("threshold_unit")).toBe(true);
  expect(url.searchParams.get("threshold_unit")).toBe("");
});

describe("document review contract", () => {
  it("sends the opened version only with deliberate completion and preserves false on reopen", async () => {
    fetchMock.mockResolvedValue(resp(200, {}));
    await api.updateDocument("family", "document", { extraction_reviewed: true, review_version: 7 });
    expect(lastCall()[0]).toBe(`${BASE}/families/family/documents/document`);
    expect(lastCall()[1].method).toBe("PATCH");
    expect(JSON.parse(lastCall()[1].body as string)).toEqual({ extraction_reviewed: true, review_version: 7 });
    await api.updateDocument("family", "document", { extraction_reviewed: false });
    expect(JSON.parse(lastCall()[1].body as string)).toEqual({ extraction_reviewed: false });
    await api.updateDocument("family", "document", { tags: ["clinic"] });
    expect(JSON.parse(lastCall()[1].body as string)).toEqual({ tags: ["clinic"] });
  });

  it("keeps both preview version tokens without altering an older response", async () => {
    const preview = { member_id: "person", text_preview: "", candidates: [], extraction_review_version: 7 };
    fetchMock.mockResolvedValueOnce(resp(200, preview)).mockResolvedValueOnce(resp(200, preview))
      .mockResolvedValueOnce(resp(200, { member_id: "person", text_preview: "", candidates: [] }));
    expect((await api.extractDocument("family", "document")).extraction_review_version).toBe(7);
    expect((await api.labExtractDocument("family", "document")).extraction_review_version).toBe(7);
    expect((await api.extractDocument("family", "old-document")).extraction_review_version).toBeUndefined();
  });
});

it("clears all assessment and medical drafts in both storage classes at a boundary", async () => {
  for (const storage of [localStorage, sessionStorage]) {
    for (const key of ["dm-assessment-draft:m1:phq9", "dm-assessment-draft:m2:gad7", "journal-draft:m1:today", WORKOUT_DRAFT_KEY]) storage.setItem(key, "PHI-sentinel");
    storage.setItem("mm-theme", "dark");
  }
  clearTokens();
  for (const storage of [localStorage, sessionStorage]) {
    expect(storage.getItem("dm-assessment-draft:m1:phq9")).toBeNull();
    expect(storage.getItem("dm-assessment-draft:m2:gad7")).toBeNull();
    expect(storage.getItem("journal-draft:m1:today")).toBeNull();
    expect(storage.getItem(WORKOUT_DRAFT_KEY)).toBeNull();
    expect(storage.getItem("mm-theme")).toBe("dark");
  }
});

it("clears the remembered family and person selection at a session boundary", () => {
  localStorage.setItem("mm-active-unit", "family-1");
  localStorage.setItem("mm-active-member:family-1", "person-1");
  localStorage.setItem("mm-theme", "dark");
  clearTokens();
  expect(localStorage.getItem("mm-active-unit")).toBeNull();
  expect(localStorage.getItem("mm-active-member:family-1")).toBeNull();
  expect(localStorage.getItem("mm-theme")).toBe("dark");
});

it("refuses a private download body that finishes after its owner signed out", async () => {
  let finish!: (blob: Blob) => void;
  fetchMock.mockResolvedValue({ ...resp(200), blob: () => new Promise<Blob>((r) => { finish = r; }) });
  const download = api.downloadDocument("fam", "doc").catch((e: unknown) => e);
  await new Promise((r) => setTimeout(r, 0));
  clearTokens(); finish(new Blob(["PHI-sentinel"]));
  expect(await download).toBeInstanceOf(NetworkError);
});

it("email verification without signup credentials preserves the current session boundary", async () => {
  const owner = sessionIdentity();
  fetchMock.mockResolvedValue(resp(200, { purpose: "verify", email: "fictional@example.test" }));
  await api.verifyEmailLink(HANDLE);
  expect(sessionIdentity()).toBe(owner);
  expect(lastCall()[1].headers).toMatchObject({ "X-Session-Transport": "browser", "X-DossierMD-CSRF": "1" });
});

describe("bulk proof header isolation", () => {
  it("proactively obtains proof without replacing the session", async () => {
    fetchMock.mockResolvedValueOnce(resp(200, {step_up_token:"receipt-sentinel",expires_at:"2099-01-01T00:00:00Z"}));
    const before=sessionIdentity();
    await api.stepUp({purpose:"bulk_egress",family_id:"family",current_password:"secret"});
    expect(sessionIdentity()).toBe(before);
    expect(fetchMock.mock.calls[0][0]).toBe(`${BASE}/auth/step-up`);
  });
  it("carries receipts only on protected headers, with independent CSV filters", async () => {
    fetchMock.mockImplementation(async()=>({...resp(200,{}),blob:async()=>new Blob(["file"])}));
    const token="receipt-sentinel";
    await api.downloadArchive("family",{stepUpToken:token});
    await api.downloadBackup("family",{stepUpToken:token});
    await api.requestExport("family","archive",{stepUpToken:token});
    await api.downloadExportJob("family","job",{stepUpToken:token});
    await api.exportMeasurementsCsv("family",{metric_type:"other",custom_metric:"mood",source:"manual"},{stepUpToken:token});
    for(const [url,init] of fetchMock.mock.calls){expect(String(url)).not.toContain(token);expect(String(init.body)).not.toContain(token);expect(new Headers(init.headers).get("X-Step-Up-Token")).toBe(token);}
    expect(String(fetchMock.mock.calls[4][0])).toContain("custom_metric=mood");
    fetchMock.mockClear();await api.listExports("family");expect(new Headers(fetchMock.mock.calls[0][1].headers).has("X-Step-Up-Token")).toBe(false);
  });
  it.each([400,428,429,503])("proof refusal %s keeps credentials and local PHI",async status=>{
    const ended=vi.fn();window.addEventListener("dm-session-ended",ended);window.addEventListener("dm-local-phi-cleared",ended);
    fetchMock.mockResolvedValueOnce(resp(status,{detail:{code:status===428?"recent_auth_required":"reauth_failed",purpose:"bulk_egress",message:"safe"}}));
    const before=sessionIdentity();await expect(api.stepUp({purpose:"bulk_egress",family_id:"family",current_password:"secret"})).rejects.toBeInstanceOf(ApiError);
    expect(sessionIdentity()).toBe(before);expect(ended).not.toHaveBeenCalled();window.removeEventListener("dm-session-ended",ended);window.removeEventListener("dm-local-phi-cleared",ended);
  });
});
it("never automatically replays a proof POST after a 401",async()=>{
  fetchMock.mockImplementation(async(input)=>String(input).endsWith("/auth/refresh")?resp(200,{access_token:"new",refresh_token:"new"}):resp(401,{detail:"expired"}));
  await expect(api.stepUp({purpose:"bulk_egress",family_id:"family",current_password:"secret"})).rejects.toBeInstanceOf(ApiError);
  expect(fetchMock.mock.calls.filter(([url])=>String(url).endsWith("/auth/step-up"))).toHaveLength(1);
});
it("never automatically replays a preparation POST after a 401",async()=>{
  fetchMock.mockImplementation(async(input)=>String(input).endsWith("/auth/refresh")?resp(200,{access_token:"new",refresh_token:"new"}):resp(401,{detail:"expired"}));
  await expect(api.requestExport("family","archive",{stepUpToken:"receipt-sentinel"})).rejects.toBeInstanceOf(ApiError);
  expect(fetchMock.mock.calls.filter(([url])=>String(url).endsWith("/families/family/exports"))).toHaveLength(1);
});
describe("code-aware connection transport", () => {
  const code = "DC1-0123-4567-89AB-CDEF-GHJK";
  it("uses metadata GET, bodyless mint POST, empty DELETE, then code-only request", async () => {
    fetchMock.mockResolvedValueOnce(resp(200, { exists: false }))
      .mockResolvedValueOnce(resp(201, { code, expires_at: "2099-11-17T12:00:00Z" }))
      .mockResolvedValueOnce(resp(204))
      .mockResolvedValueOnce(resp(201, { id: "connection" }));
    expect(await api.connectionCodeStatus("family")).toEqual({ exists: false });
    expect((await api.createConnectionCode("family")).code).toBe(code);
    expect(await api.deleteConnectionCode("family")).toBeUndefined();
    await api.requestConnection("family", code, "Sibling");
    expect(fetchMock.mock.calls.map(([url, opts]) => [url, opts.method])).toEqual([
      [BASE + "/units/family/connection-code", "GET"],
      [BASE + "/units/family/connection-code", "POST"],
      [BASE + "/units/family/connection-code", "DELETE"],
      [BASE + "/units/family/connections", "POST"],
    ]);
    expect(fetchMock.mock.calls[1][1].body).toBeUndefined();
    expect(JSON.parse(fetchMock.mock.calls[3][1].body)).toEqual({ connection_code: code, relationship_label: "Sibling" });
    expect(JSON.stringify(localStorage)).not.toContain(code);
    expect(JSON.stringify(sessionStorage)).not.toContain(code);
  });
  it.each([429, 503, 410])("preserves authentication on a %s refusal", async status => {
    fetchMock.mockResolvedValue(resp(status, { detail: { message: "Wait before trying again." } }));
    await expect(api.createConnectionCode("family")).rejects.toMatchObject({ status });
    expect(hasSession()).toBe(true);
  });
});

describe("generation-bound recovery acknowledgement", () => {
  it("sends an authenticated bounded online write and accepts empty 204", async () => {
    const body = { recovery_generation: "00000000-0000-4000-8000-000000000001", saved: true as const };
    fetchMock.mockResolvedValueOnce(resp(204));
    await expect(api.twofaAcknowledge(body)).resolves.toBeUndefined();
    const [url, init] = lastCall();
    expect(url).toBe(`${BASE}/auth/2fa/recovery/acknowledge`);
    expect(init.method).toBe("POST");
    expect(new Headers(init.headers).get("Authorization")).toBe("Bearer tok-A");
    expect(JSON.parse(init.body as string)).toEqual(body);
    expect(init.signal).toBeInstanceOf(AbortSignal);
  });

  it("does not refresh or replay an acknowledgement after a 401", async () => {
    fetchMock.mockImplementation(async (input) => String(input).endsWith("/auth/refresh")
      ? resp(200, { access_token: "refreshed-access", refresh_token: "refreshed-refresh", token_type: "bearer" })
      : resp(401, { detail: "Session expired" }));
    await expect(api.twofaAcknowledge({ recovery_generation: "00000000-0000-4000-8000-000000000001", saved: true }))
      .rejects.toMatchObject({ status: 401, message: "Session expired" });
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(lastCall()[0]).toBe(`${BASE}/auth/2fa/recovery/acknowledge`);
  });

  it("does not automatically replay a replaced-generation acknowledgement", async () => {
    fetchMock.mockResolvedValueOnce(resp(409, { detail: "recovery_codes_replaced" }));
    await expect(api.twofaAcknowledge({ recovery_generation: "00000000-0000-4000-8000-000000000001", saved: true }))
      .rejects.toMatchObject({ status: 409, detail: "recovery_codes_replaced" });
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});

it("preserves Retry-After for mutation refusals without ending the session", async () => {
  const response = resp(429, { detail: "Too many attempts" });
  response.headers.set("Retry-After", "60");
  fetchMock.mockResolvedValueOnce(response);
  await expect(api.claimSelf("fam1", "m2", "code")).rejects.toMatchObject({ status: 429, retryAfterSeconds: 60 });
  expect(hasSession()).toBe(true);
});

// Quota/family/churn refusals are capacity, never authority — exact copy, session kept.
it.each([
  [409, "member_limit_reached", "This family has reached its person limit. Remove a person you no longer track, or ask your operator to raise the limit."],
  [409, "user_limit_reached", "This family has reached its login limit. Ask your operator to raise the limit."],
  [413, "storage_limit_reached", "This family has reached its storage limit. Free up space or ask your operator to raise the limit."],
  [409, "family_already_exists", "This account already belongs to a family. To join or manage a different household, use a separate login."],
  [429, "person_creation_limit", "You have reached today's limit of 20 new people. Try again in 90 minutes."],
])("maps %s %s to its fixed copy and keeps the session", async (status, code, message) => {
  const response = resp(status, { detail: { code, message: "server copy" } });
  if (status === 429) response.headers.set("Retry-After", "5400");
  fetchMock.mockResolvedValueOnce(response);
  await expect(api.createMember("fam1", { display_name: "Rose" } as never)).rejects.toMatchObject({ status, message });
  expect(hasSession()).toBe(true);
  expect(fetchMock).toHaveBeenCalledTimes(1);
});

it("keeps the server's message for a quota code at the wrong status", async () => {
  fetchMock.mockResolvedValueOnce(resp(409, { detail: { code: "storage_limit_reached", message: "server copy" } }));
  await expect(api.createMember("fam1", { display_name: "Rose" } as never)).rejects.toMatchObject({ status: 409, message: "server copy" });
});

it("mints and cancels claim authority on the scoped collection with JSON credentials", async () => {
  fetchMock.mockResolvedValueOnce(resp(201, { id: "g1", token: "one-use", expires_at: "2026-10-19T00:00:00Z" }));
  const body = { claimant_user_id: "other", current_password: "secret", totp_code: "123456" };
  await api.createClaimGrant("family", "person", body);
  let [url, init] = lastCall();
  expect(url).toBe(`${BASE}/families/family/members/person/claim-grants`);
  expect(init.method).toBe("POST");
  expect(JSON.parse(init.body as string)).toEqual(body);
  fetchMock.mockResolvedValueOnce(resp(204));
  await api.revokeClaimGrants("family", "person");
  [url, init] = lastCall();
  expect(url).toBe(`${BASE}/families/family/members/person/claim-grants`);
  expect(init.method).toBe("DELETE");
  expect(init.body).toBeUndefined();
});

describe("Assistant domain refusals preserve the session", () => {
  it.each([404, 409])("classifies JSON %s as local, retaining 401/403 controls", (status) => {
    expect(isSessionRejected(new ApiError(status, "conversation not found"))).toBe(false);
    for (const denied of [401, 403]) expect(isSessionRejected(new ApiError(denied, "denied", undefined, true))).toBe(true);
  });
  const operations = [
    ["list", () => api.listAssistantThreads("f1")],
    ["create", () => api.createAssistantThread("f1", {})],
    ["rename", () => api.renameAssistantThread("f1", "t1", "title")],
    ["delete", () => api.deleteAssistantThread("f1", "t1")],
    ["detail", () => api.getAssistantThread("f1", "t1")],
    ["append", () => api.assistantChat("f1", { question: "q", thread_id: "t1" })],
    ["preflight stream", () => assistantChatStream("f1", { question: "q", thread_id: "t1" }, () => {})],
  ] as const;
  it.each(operations)("preserves tokens and local drafts after actual JSON %s refusals", async (_name, operation) => {
    localStorage.setItem("dm-workout-draft", "existing vault sentinel");
    localStorage.setItem("dm-journal-draft", "queued write sentinel");
    localStorage.setItem("mm-device-id", "existing-device");
    const before = { ...localStorage };
    for (const status of [404, 409]) {
      const detail = status === 404 ? "conversation not found" : { code: "conversation_history_unavailable", message: "conversation unavailable" };
      fetchMock.mockResolvedValueOnce(new Response(JSON.stringify({ detail }), { status, headers: {
        "content-type": "application/json", "X-Request-ID": "d2959ed8-d071-45dd-970b-ad3570aeeae6",
      } }));
      const error = await operation().catch((e: unknown) => e);
      expect(error).toBeInstanceOf(ApiError);
      expect(isSessionRejected(error)).toBe(false);
      expect(error).toMatchObject({ status, detail, isApiResponse: true, requestId: "d2959ed8-d071-45dd-970b-ad3570aeeae6" });
      expect(hasSession()).toBe(true);
      expect({ ...localStorage }).toEqual(before);
    }
  });
  it.each(["conversation_unavailable", undefined])("decodes SSE error code %s without session teardown", async (code) => {
    const frame = { type: "error", code, message: "This conversation is no longer available. Start a new conversation." };
    fetchMock.mockResolvedValueOnce(new Response(`data: ${JSON.stringify(frame)}\n\n`, {
      status: 200, headers: { "content-type": "text/event-stream" },
    }));
    const before = { ...localStorage };
    const error = await assistantChatStream("f1", { question: "q" }, () => {}).catch((e: unknown) => e);
    expect(error).toMatchObject({ status: 500, detail: code ? { code } : undefined });
    expect(isSessionRejected(error)).toBe(false);
    expect({ ...localStorage }).toEqual(before);
  });
});

describe("target-family availability", () => {
  it("sends only the selected family and preserves account-only discovery", async () => {
    fetchMock.mockResolvedValue(resp(200, { public_api: false }));
    await api.featureFlags("family B");
    expect(fetchUrl(fetchMock.mock.calls[0][0]).pathname).toBe(`${BASE}/feature-flags`);
    expect(fetchUrl(fetchMock.mock.calls[0][0]).searchParams.get("family_id")).toBe("family B");
    await api.featureFlags();
    expect(fetchUrl(fetchMock.mock.calls[1][0]).pathname).toBe(`${BASE}/feature-flags`);
    expect(fetchUrl(fetchMock.mock.calls[1][0]).search).toBe("");
  });

  it.each([404, 409, 422])("retains the session after a local policy/refusal %s", async status => {
    const owner = sessionIdentity();
    fetchMock.mockResolvedValue(resp(status, { detail: "feature not available" }));
    await expect(api.featureFlags("B")).rejects.toMatchObject({ status });
    expect(hasSession()).toBe(true);
    expect(sessionIdentity()).toEqual(owner);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});

// Foreground readers must forward cancellation before transport.
it("listRecords: retired clinical read starts no transport", async () => {
  const abort = new AbortController(); abort.abort();
  fetchMock.mockResolvedValue(resp(200, []));
  await expect(api.listRecords("f", {}, abort.signal)).rejects.toMatchObject({ name: "AbortError" });
  expect(fetchMock).not.toHaveBeenCalled();
});
it("conditionCatalog: retired clinical read starts no transport", async () => {
  const abort = new AbortController(); abort.abort();
  fetchMock.mockResolvedValue(resp(200, []));
  await expect(api.conditionCatalog("f", {}, abort.signal)).rejects.toMatchObject({ name: "AbortError" });
  expect(fetchMock).not.toHaveBeenCalled();
});
it("listGeneticVariants: retired clinical read starts no transport", async () => {
  const abort = new AbortController(); abort.abort();
  fetchMock.mockResolvedValue(resp(200, []));
  await expect(api.listGeneticVariants("f", {}, { signal: abort.signal })).rejects.toMatchObject({ name: "AbortError" });
  expect(fetchMock).not.toHaveBeenCalled();
});
it("getLabCatalog: retired clinical read starts no transport", async () => {
  const abort = new AbortController(); abort.abort();
  fetchMock.mockResolvedValue(resp(200, []));
  await expect(api.getLabCatalog("f", abort.signal)).rejects.toMatchObject({ name: "AbortError" });
  expect(fetchMock).not.toHaveBeenCalled();
});
it("listLabPanels: retired clinical read starts no transport", async () => {
  const abort = new AbortController(); abort.abort();
  fetchMock.mockResolvedValue(resp(200, []));
  await expect(api.listLabPanels("f", "m", { signal: abort.signal })).rejects.toMatchObject({ name: "AbortError" });
  expect(fetchMock).not.toHaveBeenCalled();
});
it("getBiologicalAge: retired clinical read starts no transport", async () => {
  const abort = new AbortController(); abort.abort();
  fetchMock.mockResolvedValue(resp(200, []));
  await expect(api.getBiologicalAge("f", "m", abort.signal)).rejects.toMatchObject({ name: "AbortError" });
  expect(fetchMock).not.toHaveBeenCalled();
});
it("analyteTrend: retired clinical read starts no transport", async () => {
  const abort = new AbortController(); abort.abort();
  fetchMock.mockResolvedValue(resp(200, []));
  await expect(api.analyteTrend("f", "m", "hba1c", { signal: abort.signal })).rejects.toMatchObject({ name: "AbortError" });
  expect(fetchMock).not.toHaveBeenCalled();
});
it("getDocument: retired clinical read starts no transport", async () => {
  const abort = new AbortController(); abort.abort();
  fetchMock.mockResolvedValue(resp(200, []));
  await expect(api.getDocument("f", "d", abort.signal)).rejects.toMatchObject({ name: "AbortError" });
  expect(fetchMock).not.toHaveBeenCalled();
});
it("listDocuments: retired clinical read starts no transport", async () => {
  const abort = new AbortController(); abort.abort();
  fetchMock.mockResolvedValue(resp(200, []));
  await expect(api.listDocuments("f", {}, abort.signal)).rejects.toMatchObject({ name: "AbortError" });
  expect(fetchMock).not.toHaveBeenCalled();
});
it("listCollections: retired clinical read starts no transport", async () => {
  const abort = new AbortController(); abort.abort();
  fetchMock.mockResolvedValue(resp(200, []));
  await expect(api.listCollections("f", {}, abort.signal)).rejects.toMatchObject({ name: "AbortError" });
  expect(fetchMock).not.toHaveBeenCalled();
});
it("getCollection: retired clinical read starts no transport", async () => {
  const abort = new AbortController(); abort.abort();
  fetchMock.mockResolvedValue(resp(200, []));
  await expect(api.getCollection("f", "c", abort.signal)).rejects.toMatchObject({ name: "AbortError" });
  expect(fetchMock).not.toHaveBeenCalled();
});
it("familyHistory: retired clinical read starts no transport", async () => {
  const abort = new AbortController(); abort.abort();
  fetchMock.mockResolvedValue(resp(200, []));
  await expect(api.familyHistory("f", {}, abort.signal)).rejects.toMatchObject({ name: "AbortError" });
  expect(fetchMock).not.toHaveBeenCalled();
});
it("hereditaryRisk: retired clinical read starts no transport", async () => {
  const abort = new AbortController(); abort.abort();
  fetchMock.mockResolvedValue(resp(200, []));
  await expect(api.hereditaryRisk("f", "m", abort.signal)).rejects.toMatchObject({ name: "AbortError" });
  expect(fetchMock).not.toHaveBeenCalled();
});
it("extractDocument: retired clinical read starts no transport", async () => {
  const abort = new AbortController(); abort.abort();
  fetchMock.mockResolvedValue(resp(200, []));
  await expect(api.extractDocument("f", "d", "dmy", abort.signal)).rejects.toMatchObject({ name: "AbortError" });
  expect(fetchMock).not.toHaveBeenCalled();
});
it("labExtractDocument: retired clinical read starts no transport", async () => {
  const abort = new AbortController(); abort.abort();
  fetchMock.mockResolvedValue(resp(200, []));
  await expect(api.labExtractDocument("f", "d", "dmy", abort.signal)).rejects.toMatchObject({ name: "AbortError" });
  expect(fetchMock).not.toHaveBeenCalled();
});
it("listInbox: retired clinical read starts no transport", async () => {
  const abort = new AbortController(); abort.abort();
  fetchMock.mockResolvedValue(resp(200, []));
  await expect(api.listInbox("f", abort.signal)).rejects.toMatchObject({ name: "AbortError" });
  expect(fetchMock).not.toHaveBeenCalled();
});
it("getInboxItem: retired clinical read starts no transport", async () => {
  const abort = new AbortController(); abort.abort();
  fetchMock.mockResolvedValue(resp(200, []));
  await expect(api.getInboxItem("f", "i", abort.signal)).rejects.toMatchObject({ name: "AbortError" });
  expect(fetchMock).not.toHaveBeenCalled();
});
it("inboxCounts: retired clinical read starts no transport", async () => {
  const abort = new AbortController(); abort.abort();
  fetchMock.mockResolvedValue(resp(200, []));
  await expect(api.inboxCounts("f", abort.signal)).rejects.toMatchObject({ name: "AbortError" });
  expect(fetchMock).not.toHaveBeenCalled();
});

// Twin: CaptureSearchIdentityTest / SearchRoutingTests. Foreground opt-in is explicit.
it.each([undefined, false, true])("search sends private-regimen opt-in %s", async (include) => {
  fetchMock.mockResolvedValue(resp(200, { query: "Zinnia & fixture", hits: [], truncated: false }));
  await api.search("family-1", "Zinnia & fixture", include);
  const url = fetchUrl(fetchMock.mock.calls[0][0]);
  expect(url.pathname).toBe("/api/families/family-1/search");
  expect(url.searchParams.get("q")).toBe("Zinnia & fixture");
  expect(url.searchParams.get("include_own_private_regimen")).toBe(include === true ? "true" : "false");
});

describe("food batch acknowledgement", () => {
  const body = { member_id: "m-batch", logged_on: "2026-10-16", meal: "lunch",
    entries: [{ name: "Fictional oats", nutrients: { calories: 100 } }] };
  const row = { id: "food-1", member_id: "m-batch", logged_on: "2026-10-16", meal: "lunch",
    name: "Fictional oats", quantity: 1, serving_unit: "serving", nutrients: { calories: 100 }, source: "manual" };
  it.each([[row], { id: "m-batch", idempotent_replay: true }].map(result => [result]))("accepts only real rows or a replay marker: %j", async (result) => {
    fetchMock.mockResolvedValue(resp(Array.isArray(result) ? 201 : 200, result));
    expect(await api.logFoodBatch("f-batch", body, { idempotencyKey: "w2b-batch-key" })).toEqual(result);
    const [url, options] = fetchMock.mock.calls[0];
    expect(fetchUrl(url).pathname).toBe("/api/families/f-batch/food-entries/batch");
    expect(new Headers(options.headers).get("Idempotency-Key")).toBe("w2b-batch-key");
    expect(JSON.parse(options.body)).toEqual(body);
  });
  it("keeps unkeyed callers compatible", async () => {
    fetchMock.mockResolvedValue(resp(201, [row]));
    expect(await api.logFoodBatch("f-batch", body)).toEqual([row]);
    expect(new Headers(fetchMock.mock.calls[0][1].headers).has("Idempotency-Key")).toBe(false);
  });
  it.each([null, {}, [], [null], [{}], [{ ...row, member_id: "wrong" }],
    [{ ...row, id: 4 }], [{ ...row, nutrients: null }],
    [{ ...row, nutrients: { calories: "oops" } }], [{ ...row, quantity: "1" }],
    [{ ...row, quantity: null }], [{ ...row, serving_unit: 2 }], [{ ...row, source: false }],
    [{ ...row, brand: 1 }], [{ ...row, confidence: "0.5" }], [{ ...row, meal_photo_id: true }],
    { id: "m-batch" }, { id: "m-batch", idempotent_replay: false },
    { id: "m-batch", idempotent_replay: "true" }, { id: " ", idempotent_replay: true },
    { id: 42, idempotent_replay: true }, { id: "wrong", idempotent_replay: true },
  ].map(result => [result]))("refuses an unconfirmed batch response: %j", async (result) => {
    fetchMock.mockResolvedValue(resp(200, result));
    await expect(api.logFoodBatch("f-batch", body)).rejects.toThrow();
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(hasSession()).toBe(true);
  });
});

it("forwards a frozen journal PUT key and accepts its replay marker", async () => {
  await saveTokens({ access_token: "fictional-access" });
  const fetcher = vi.fn().mockResolvedValue(resp(200, { id: "journal-1", idempotent_replay: true }));
  vi.stubGlobal("fetch", fetcher);
  const body = { member_id: "m", entry_date: "2026-10-16", text: "Fictional diary", mood: 3, tags: [], record_ids: [] };
  await Reflect.apply(api.putJournalEntry, api, ["f", body, { idempotencyKey: "journal-frozen-1" }]);
  expect(fetcher.mock.calls[0][1]).toMatchObject({ method: "PUT", body: JSON.stringify(body) });
  expect(new Headers(fetcher.mock.calls[0][1].headers).get("Idempotency-Key")).toBe("journal-frozen-1");
});

it("unreadable sleep preserves the session and structured 409", async () => {
  const identity = sessionIdentity();
  const detail = { code: "sleep_data_unreadable" };
  fetchMock.mockResolvedValueOnce(resp(409, { detail }));
  await expect(api.listSleep("family", "member")).rejects.toMatchObject({ status: 409, detail });
  expect(hasSession()).toBe(true);
  expect(sessionIdentity()).toBe(identity);
  expect(fetchMock).toHaveBeenCalledTimes(1);
});

describe("factor changes publish the nested session", () => {
  const GEN_2 = "00000000-0000-4000-8000-000000000002";
  const REPLACEMENT = "55555555-5555-4555-8555-555555555555";

  it("enable publishes .session through the credential-change lock, then returns codes and generation", async () => {
    const session = access(0, "after-enable", REPLACEMENT);
    fetchMock.mockResolvedValue(resp(200, { recovery_codes: ["rc-alpha-one", "rc-alpha-two"], recovery_generation: GEN_2, session }));
    const out = (await api.twofaEnable({ code: "123456", current_password: "pw" }))!;
    expect(out.recovery_codes).toEqual(["rc-alpha-one", "rc-alpha-two"]);
    expect(out.recovery_generation).toBe(GEN_2);
    expect(storedSession()?.access_token).toBe("after-enable");
    expect(storedSession()?.session_id).toBe(REPLACEMENT);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [, init] = lastCall();
    expect(new Headers(init.headers).get("X-Session-Transport")).toBe("browser");
    expect(JSON.stringify({ ...localStorage })).not.toContain("rc-alpha"); // codes never reach storage
    // The published session is stripped; nothing else may keep its authority.
    expect("session" in out).toBe(false);
    expect(JSON.stringify(out)).not.toContain("after-enable");
  });

  // A factor change is sent once and never refreshed-and-resent, so a JSON 401 on
  // an access token that ran out while the person typed a code would end the session.
  const jwt = (exp: number) => `h.${btoa(JSON.stringify({ exp })).replace(/=+$/, "")}.s`;

  it("refreshes a nearly expired access token before entering the change", async () => {
    await saveTokens({ access_token: jwt(Math.floor(Date.now() / 1000) + 10), refresh_token: "r", token_type: "bearer" });
    fetchMock.mockReset()
      .mockResolvedValueOnce(resp(200, { access_token: "tok-fresh", refresh_token: "ref-fresh", token_type: "bearer" }))
      .mockResolvedValueOnce(resp(200, { recovery_codes: ["rc-alpha-one"], recovery_generation: GEN_2, session: access(0, "after-enable", REPLACEMENT) }));
    await api.twofaEnable({ code: "123456", current_password: "pw" });
    expect(paths()).toEqual(["/auth/refresh", "/auth/2fa/enable"]);
    expect(new Headers(fetchMock.mock.calls[1][1].headers).get("authorization")).toBe("Bearer tok-fresh");
    expect(storedSession()?.access_token).toBe("after-enable");
  });

  it("sends nothing when the access token has run out and the refresh cannot answer", async () => {
    await saveTokens({ access_token: jwt(Math.floor(Date.now() / 1000) - 5), refresh_token: "r", token_type: "bearer" });
    fetchMock.mockReset().mockRejectedValue(new TypeError("Failed to fetch"));
    const error = await api.twofaEnable({ code: "123456", current_password: "pw" }).catch((e: unknown) => e);
    expect(error).toBeInstanceOf(NetworkError);
    expect(paths().filter((p) => p !== "/auth/refresh")).toEqual([]);
    expect(hasSession()).toBe(true);
  });

  it("does not refresh an access token with time left", async () => {
    const lasting = jwt(Math.floor(Date.now() / 1000) + 600);
    await saveTokens({ access_token: lasting, refresh_token: "r", token_type: "bearer" });
    fetchMock.mockReset().mockResolvedValueOnce(resp(200, { session: access(0, "after-disable", REPLACEMENT) }));
    await api.twofaDisable("123456", { current_password: "pw" });
    expect(paths()).toEqual(["/auth/2fa/disable"]);
    expect(new Headers(fetchMock.mock.calls[0][1].headers).get("authorization")).toBe(`Bearer ${lasting}`);
  });

  it("a session-less enable answer is outcome-unknown, publishes nothing and is not retried", async () => {
    const before = storedSession();
    fetchMock.mockResolvedValue(resp(200, { recovery_codes: ["c1"], recovery_generation: GEN_2 }));
    await expect(api.twofaEnable({ code: "123456", current_password: "pw" })).rejects.toThrow(/Couldn't confirm the change/);
    expect(storedSession()).toEqual(before);
    expect(paths()).toEqual(["/auth/2fa/enable", "/auth/refresh"]);
  });

  it("disable publishes the replacement and a 204 without a session is refused", async () => {
    fetchMock.mockResolvedValue(resp(200, { session: access(0, "after-disable", REPLACEMENT) }));
    await api.twofaDisable("123456", { current_password: "pw" });
    expect(storedSession()?.access_token).toBe("after-disable");
    fetchMock.mockResolvedValue(resp(204));
    await expect(api.twofaDisable("123456", { current_password: "pw" })).rejects.toThrow();
    expect(storedSession()?.access_token).toBe("after-disable");
  });

  it.each([
    ["enable", () => api.twofaEnable({ code: "123456", current_password: "pw" }), "/auth/2fa/enable"],
    ["disable", () => api.twofaDisable("123456", { current_password: "pw" }), "/auth/2fa/disable"],
    ["a new Secret Key", () => api.activateSecretKey({ family_id: "fam-1", opaque_record: "rec" }), "/auth/strict-tno"],
  ])("recovers the session when the answer to %s is lost", async (_name, change, path) => {
    const lost = () => fetchMock.mockReset().mockRejectedValueOnce(new TypeError("Failed to fetch"));
    lost().mockResolvedValueOnce(resp(200, access(0, "recovered", REPLACEMENT)));
    expect(await change() ?? null).toBeNull();
    expect(paths()).toEqual([path, "/auth/refresh"]);
    const [sent, asked] = fetchMock.mock.calls.map(([, init]) => JSON.parse(String(init.body)).change_id);
    expect(sent).toMatch(/^[\w-]{43}$/);
    expect(asked).toBe(sent);
    expect(storedSession()?.access_token).toBe("recovered");

    // The same session goes on: the server never saved the change.
    lost().mockResolvedValueOnce(resp(200, access(1, "same", REPLACEMENT)));
    await expect(change()).rejects.toThrow("The change wasn't saved. Check your connection and try again.");
    expect(storedSession()?.access_token).toBe("same");
  });

  it("maps a 409 refresh_superseded to the fixed sign-in copy and keeps the session", async () => {
    fetchMock.mockResolvedValue(resp(409, { detail: { code: "refresh_superseded", message: "raw" } }));
    await expect(api.me()).rejects.toMatchObject({ status: 409, message: "Sign in again to continue. Your saved records are safe." });
    expect(hasSession()).toBe(true);
  });
});

/** A grant epoch signed by the issuer key derived from `issuerFill` (the epoch key is fixed). */
async function signedEpoch(issuerFill = 0x41, kid = "ep_api_test_0001"): Promise<SignedGrantEpochWire> {
  const issuerSeed = new Uint8Array(32).fill(issuerFill);
  const epochKp = xwingKeygenDerand(new Uint8Array(32).fill(0x42));
  const now = Math.floor(Date.now() / 1000);
  const u64 = (n: number) => {
    const b = new Uint8Array(8);
    new DataView(b.buffer).setBigUint64(0, BigInt(n), false);
    return b;
  };
  const msg = concatBytes(utf8Bytes("dm-grant-epoch-v1|"), utf8Bytes(kid), u64(now - 60), u64(now + 3600), epochKp.publicKey);
  return {
    kid,
    issued_at: now - 60,
    expires_at: now + 3600,
    public_key: b64uEncode(epochKp.publicKey),
    issuer_public_key: b64uEncode(await ed25519PublicKeyFromSeed(issuerSeed)),
    signature: b64uEncode(await ed25519Sign(issuerSeed, msg)),
  };
}
const paths = () => fetchMock.mock.calls.map(([url]) => String(url).replace(/\?.*$/, "").replace(/^.*\/auth\//, "/auth/"));
const pathsFetched = () => fetchMock.mock.calls.map(([url]) => fetchUrl(url).pathname.replace(/^\/api/, ""));

describe("TNO hardening (always-OPAQUE & 428 addressed family only)", () => {
  afterEach(async () => {
    setServerKeyConfirmHandler(null);
    await clearVaultCustody();
    localStorage.clear();
  });

  it("never sends plaintext password in any request body or header during OPAQUE login", async () => {
    const SECRET_PW = "s3cr3t-NeverSendInClear-99!";
    const epoch = await signedEpoch();
    setServerKeyConfirmHandler(() => true);
    fetchMock.mockImplementation(async (url: string) => {
      if (url.endsWith("/auth/vault-epoch")) return resp(200, { epoch, pub_recovery: null, tno_mode: "enforce" });
      if (url.endsWith("/auth/opaque/login/start")) {
        return resp(200, { ceremony_id: "cer-1", ke2: "AAAA" });
      }
      return resp(401, { detail: "unexpected" });
    });
    // The client-side MAC check fails on the dummy ke2: a wrong password, detected in the
    // browser, reads as the ordinary refused sign-in (401), never as a raw crypto error.
    await expect(
      api.opaqueLogin({ email: "ada@example.com", password: SECRET_PW }),
    ).rejects.toMatchObject({ status: 401, message: "Invalid email, password, or Secret Key" });
    // The pin check comes first; the sign-in goes to /auth/opaque/login/start (never /auth/login).
    expect(pathsFetched()).toEqual(["/auth/vault-epoch", "/auth/opaque/login/start"]);
    for (const [, init] of fetchMock.mock.calls as [string, RequestInit][]) {
      expect(String(init?.body ?? "")).not.toContain(SECRET_PW);
      expect(JSON.stringify(init?.headers ?? {})).not.toContain(SECRET_PW);
    }
  });

  it("sends a mailed code's grant with the first step of the sign-in", async () => {
    const epoch = await signedEpoch();
    setServerKeyConfirmHandler(() => true);
    fetchMock.mockImplementation(async (url: string) =>
      url.endsWith("/auth/vault-epoch") ? resp(200, { epoch, pub_recovery: null, tno_mode: "enforce" }) : resp(200, { ceremony_id: "c", ke2: "AAAA" }));
    const proof = { preauth_nonce: "nonce", attempt_grant: "grant" };
    await expect(api.opaqueLogin({ email: "ada@example.com", password: "pw", proof })).rejects.toMatchObject({ status: 401 });
    await expect(api.opaqueLogin({ email: "ada@example.com", password: "pw" })).rejects.toMatchObject({ status: 401 });
    const starts = (fetchMock.mock.calls as [string, RequestInit][])
      .filter(([url]) => url.endsWith("/auth/opaque/login/start"))
      .map(([, init]) => JSON.parse(String(init.body)));
    expect(starts).toEqual([
      { email: "ada@example.com", ke1: expect.any(String), ...proof },
      { email: "ada@example.com", ke1: expect.any(String) },
    ]);
  });

  it("refuses a sign-in before it sends anything when the server's keys cannot be verified", async () => {
    const credentials = { email: "ada@example.com", password: "pw" };
    // 1. The check cannot be completed (no usable epoch): the fixed sentence, shared with iOS.
    fetchMock.mockImplementation(async () => resp(200, { epoch: null, pub_recovery: null, tno_mode: "enforce" }));
    const unverified = await api.opaqueLogin(credentials).catch((e: unknown) => e);
    expect(unverified).toBeInstanceOf(ApiError);
    expect((unverified as ApiError).message).toBe(SERVER_KEYS_UNVERIFIED_MESSAGE);
    expect(SERVER_KEYS_UNVERIFIED_MESSAGE).toBe("Couldn't check that this is the right DossierMD server. Try again.");
    expect(pathsFetched()).toEqual(["/auth/vault-epoch"]);

    // 2. A first-use prompt the person declines.
    const epochA = await signedEpoch(0x41);
    fetchMock.mockReset().mockImplementation(async () => resp(200, { epoch: epochA, pub_recovery: null, tno_mode: "enforce" }));
    setServerKeyConfirmHandler(() => false);
    await expect(api.opaqueLogin(credentials)).rejects.toMatchObject({
      message: "Server security key fingerprint was not confirmed.",
    });
    expect(pathsFetched()).toEqual(["/auth/vault-epoch"]);

    // 3. A pinned server whose issuer key changed: a hard refusal, with no way to accept it.
    setServerKeyConfirmHandler(() => true);
    fetchMock.mockReset().mockImplementation(async (url: string) =>
      url.endsWith("/auth/vault-epoch") ? resp(200, { epoch: epochA, pub_recovery: null, tno_mode: "enforce" }) : resp(200, { ceremony_id: "c", ke2: "AAAA" }));
    await expect(api.opaqueLogin(credentials)).rejects.toMatchObject({ status: 401 });
    const epochB = await signedEpoch(0x99);
    const confirm = vi.fn().mockResolvedValue(true);
    setServerKeyConfirmHandler(confirm);
    fetchMock.mockReset().mockImplementation(async () => resp(200, { epoch: epochB, pub_recovery: null, tno_mode: "enforce" }));
    const mismatch = await api.opaqueLogin(credentials).catch((e: unknown) => e);
    expect(mismatch).toBeInstanceOf(ApiError);
    expect((mismatch as ApiError).message).toBe(SERVER_KEY_MISMATCH_MESSAGE);
    expect(confirm).not.toHaveBeenCalled();
    expect(pathsFetched()).toEqual(["/auth/vault-epoch"]);

    // 4. An outage stays an outage (the form's own offline copy), and still sends nothing else.
    fetchMock.mockReset().mockRejectedValue(new TypeError("Failed to fetch"));
    await expect(api.opaqueLogin(credentials)).rejects.toBeInstanceOf(NetworkError);
    expect(pathsFetched()).toEqual(["/auth/vault-epoch"]);
  });

  it("says the device clock is wrong when it puts the server's fresh epoch outside its validity window", async () => {
    const credentials = { email: "ada@example.com", password: "pw" };
    const epoch = await signedEpoch(0x41);
    setServerKeyConfirmHandler(() => true);
    fetchMock.mockImplementation(async () => resp(200, { epoch, pub_recovery: null, tno_mode: "enforce" }));
    // Two hours fast: past the epoch's hour plus its five-minute grace.
    const realNow = Date.now();
    const clock = vi.spyOn(Date, "now").mockReturnValue(realNow + 2 * 3600 * 1000);
    try {
      const refused = await api.opaqueLogin(credentials).catch((e: unknown) => e);
      expect(refused).toBeInstanceOf(ApiError);
      expect((refused as ApiError).message).toBe(DEVICE_CLOCK_WRONG);
      expect(pathsFetched()).toEqual(["/auth/vault-epoch"]);
    } finally {
      clock.mockRestore();
    }
    // With the clock right, the same epoch passes the check and the sign-in goes on.
    fetchMock.mockReset().mockImplementation(async (url: string) =>
      url.endsWith("/auth/vault-epoch") ? resp(200, { epoch, pub_recovery: null, tno_mode: "enforce" }) : resp(200, { ceremony_id: "c", ke2: "AAAA" }));
    await expect(api.opaqueLogin(credentials)).rejects.toMatchObject({ status: 401 });
    expect(pathsFetched()).toEqual(["/auth/vault-epoch", "/auth/opaque/login/start"]);
  });

  it("builds no key bundle or recovery escrow at sign-up until the server's keys are verified", async () => {
    fetchMock.mockImplementation(async (url: string) => {
      if (url.endsWith("/auth/opaque/register/start")) {
        return resp(200, {
          ceremony_id: "cer-1", evaluated_element: "AAAA", server_public_key: "AAAA", pub_recovery: null,
          user_id: "99999999-8888-7777-6666-555555555555", family_id: "11111111-2222-3333-4444-555555555555",
        });
      }
      // No usable epoch: the check cannot be completed. It used to be skipped in this case.
      return resp(200, { epoch: null, pub_recovery: null, tno_mode: "enforce" });
    });
    await expect(api.opaqueRegister({
      email: "ada@example.com", password: "s3cr3t-SignupPassword-42!", display_name: "Ada", family_name: "Lovelace",
      country: "GB",
      acceptance: { age_confirmed: true, terms_version: "1", privacy_version: "1", health_consent: true } as never,
    })).rejects.toMatchObject({ message: SERVER_KEYS_UNVERIFIED_MESSAGE });
    expect(pathsFetched()).toEqual(["/auth/opaque/register/start", "/auth/vault-epoch"]);
  });

  it("fails a second-factor sign-in whose vault stays locked, instead of opening a session that can read nothing", async () => {
    const challenge = "ch-locked";
    stashPendingTwofaMuk(new Uint8Array(32).fill(0x3c), challenge);
    fetchMock.mockImplementation(async (url: string) =>
      // The key bundle cannot be opened with this key (it is not even well-formed).
      url.endsWith("/auth/vault-keys")
        ? resp(200, { user_id: "usr-1", wrapped_user_keys: "AAAA", family_keys: [], demo_bundles: [], vault_epoch: {} })
        : resp(204));
    const failure = await api.completeOpaqueFactor(challenge, async () => "verified").catch((e: unknown) => e);
    expect(failure).toBeInstanceOf(ApiError);
    expect((failure as ApiError).message).toBe(VAULT_UNLOCK_FAILED_MESSAGE);
    expect(VAULT_UNLOCK_FAILED_MESSAGE).toBe("Couldn't unlock your encryption keys on this device. Sign in again.");
    // The session the sign-in saved is given up, and the form goes back to the password step.
    expect(signinAbandoned(failure)).toBe(true);
    expect(hasSession()).toBe(false);
    expect(isOpaqueSession("usr-1")).toBe(false);
  });

  it("fails the sign-in when the pending key outlived its five minutes, and leaves a keyless challenge alone", async () => {
    vi.useFakeTimers();
    try {
      stashPendingTwofaMuk(new Uint8Array(32).fill(0x3c), "ch-slow");
      await vi.advanceTimersByTimeAsync(5 * 60_000 + 1);
      fetchMock.mockImplementation(async () => resp(204));
      const late = await api.completeOpaqueFactor("ch-slow", async () => "verified").catch((e: unknown) => e);
      expect((late as ApiError).message).toBe(VAULT_UNLOCK_FAILED_MESSAGE);
      expect(signinAbandoned(late)).toBe(true);
    } finally {
      vi.useRealTimers();
    }
    // A passkey sign-in that asks for a code never had a key: nothing to unlock, nothing to fail.
    await saveTokens({ access_token: "tok-P", refresh_token: "ref-P", token_type: "bearer" });
    fetchMock.mockReset();
    expect(await api.completeOpaqueFactor("ch-passkey-first", async () => "verified")).toBe("verified");
    expect(fetchMock).not.toHaveBeenCalled();
    expect(hasSession()).toBe(true);
  });

  it("unlocks with the pending key after the second factor and marks the session as opened by OPAQUE", async () => {
    const epoch = await signedEpoch();
    setServerKeyConfirmHandler(() => true);
    stashPendingTwofaMuk(new Uint8Array(32).fill(0x3c), "ch-ok");
    fetchMock.mockImplementation(async () =>
      resp(200, { user_id: "usr-1", has_secret_key: false, family_keys: [], demo_bundles: [], vault_epoch: epoch }));
    // The round's own POST raises the sign-in boundary that used to destroy the key it needed.
    const round = async () => {
      window.dispatchEvent(new CustomEvent("dm-browser-boundary", { detail: false }));
      return "verified";
    };
    expect(await api.completeOpaqueFactor("ch-ok", round)).toBe("verified");
    expect(pathsFetched()).toEqual(["/auth/vault-keys"]);
    expect(isOpaqueSession("usr-1")).toBe(true);
    expect(hasSession()).toBe(true);
  });

  // This test used to stop at a password-era `{status: "verification_sent"}` reply to the start
  // (one request). The start now answers `verification_required` and the SAME ceremony is
  // finished with the mailed code, so the whole sign-up is checked: every request it sends.
  it("never sends plaintext password in any request body or header during OPAQUE sign-up", async () => {
    const SECRET_PW = "s3cr3t-SignupPassword-42!";
    const { FakeOpaqueServer, MAILED_CODE, expectNeverOnWire } = await import("@/test/opaqueServer");
    const server = new FakeOpaqueServer();
    setServerKeyConfirmHandler(() => true);
    fetchMock.mockImplementation(server.fetch);
    const pending = await api.opaqueRegister({
      email: "ada@example.com",
      password: SECRET_PW,
      display_name: "Ada",
      family_name: "Lovelace",
      country: "GB",
      acceptance: { age_confirmed: true, terms_version: "1", privacy_version: "1", health_consent: true } as never,
    });
    expect(pending).toMatchObject({ status: "verification_sent" });
    expect(server.requests[0].path).toBe("/auth/opaque/register/start");
    const done = await (pending as PendingOpaqueSignup).finish(MAILED_CODE);
    expect(done.recovery_code).toBeTruthy();
    // The phrase is made in this browser, not sent by the server. The session must still wait
    // for it to be acknowledged, or the signed-in user is published and the page that shows the
    // phrase is replaced before anyone sees it.
    expect(testBrowserSession.state()).toBe("recovery_pending");
    const sentPaths = server.requests.map((r) => r.path);
    expect(sentPaths).toEqual(["/auth/opaque/register/start", "/auth/vault-epoch", "/auth/opaque/register/finish"]);
    expect(sentPaths).not.toContain("/auth/register");
    expect(sentPaths).not.toContain("/auth/register/verify");
    expectNeverOnWire(server, SECRET_PW);
  });

  it("refuses a 428 naming a different detail.family_id without retrying or sending vault keys", async () => {
    const famA = "11111111-2222-3333-4444-555555555555";
    const famB = "99999999-8888-7777-6666-555555555555";
    fetchMock.mockResolvedValueOnce(
      resp(428, {
        detail: {
          code: "vault_locked",
          family_id: famB,
        },
      }),
    );
    await expect(api.listMembers(famA)).rejects.toMatchObject({
      status: 428,
      message: expect.stringMatching(/different family/i),
    });
    // Must NOT retry and must NOT send X-Vault-Grant for famB:
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const headers = new Headers((fetchMock.mock.calls[0][1] as RequestInit)?.headers);
    expect(headers.get("X-Vault-Grant")).toBeNull();
  });
});

describe("TNO minimal X-Vault-Grant retry and voice journal sealing", () => {
  // A first-seen server key needs the person's confirmation; these tests stand in for one who gave it.
  beforeEach(() => {
    setServerKeyConfirmHandler(() => true);
  });
  afterEach(() => {
    setServerKeyConfirmHandler(null);
  });
  const familyId = "11111111-2222-3333-4444-555555555555";
  const otherFamilyId = "99999999-8888-7777-6666-555555555555";
  const epochSeed = new Uint8Array(32).fill(0x42);

  async function setupUnlockedFamily(): Promise<{
    epoch: SignedGrantEpochWire;
    epochKp: ReturnType<typeof xwingKeygenDerand>;
  }> {
    const issuerSeed = new Uint8Array(32).fill(0x41);
    const issuerPub = await ed25519PublicKeyFromSeed(issuerSeed);
    const epochKp = xwingKeygenDerand(epochSeed);
    const now = Math.floor(Date.now() / 1000);
    const kid = "ep_wp8_test_0001";
    const issuedAt = now - 60;
    const expiresAt = now + 3600;
    const u64 = (n: number) => {
      const b = new Uint8Array(8);
      new DataView(b.buffer).setBigUint64(0, BigInt(n), false);
      return b;
    };
    const msg = concatBytes(
      utf8Bytes("dm-grant-epoch-v1|"),
      utf8Bytes(kid),
      u64(issuedAt),
      u64(expiresAt),
      epochKp.publicKey,
    );
    const sig = await ed25519Sign(issuerSeed, msg);
    const epoch: SignedGrantEpochWire = {
      kid,
      issued_at: issuedAt,
      expires_at: expiresAt,
      public_key: b64uEncode(epochKp.publicKey),
      issuer_public_key: b64uEncode(issuerPub),
      signature: b64uEncode(sig),
    };
    await storeVaultBundles(
      [
        {
          familyId,
          keyEpoch: 1,
          dkStandard: new Uint8Array(32).fill(0x11),
          dkPrivate: new Uint8Array(32).fill(0x22),
          privVaultSeed: new Uint8Array(32).fill(0x33),
          privVaultPrivateSeed: new Uint8Array(32).fill(0x44),
        },
      ],
      epoch,
    );
    return { epoch, epochKp };
  }

  async function extractGrantFlags(
    init: RequestInit | undefined,
    epoch: SignedGrantEpochWire,
    epochKp: ReturnType<typeof xwingKeygenDerand>,
    method: string,
    path: string,
  ): Promise<number> {
    const headers = new Headers(init?.headers);
    const grant = headers.get("X-Vault-Grant");
    expect(grant).toBeTruthy();
    const bearer = (headers.get("authorization") ?? "").replace(/^Bearer\s+/i, "");
    const raw = b64uDecode(grant!);
    const kidLen = utf8Bytes(epoch.kid).length;
    const tsBytes = raw.subarray(1 + kidLen, 1 + kidLen + 8);
    const kemStart = 1 + kidLen + 8;
    const kemCt = raw.subarray(kemStart, kemStart + 1120);
    const nonce = raw.subarray(kemStart + 1120, kemStart + 1120 + 12);
    const ct = raw.subarray(kemStart + 1120 + 12);
    const ss = xwingDecaps(kemCt, epochKp);
    const tokenHash = await sha256(utf8Bytes(bearer));
    const cleanPath = path.split("?")[0];
    const aad = concatBytes(
      utf8Bytes("dm-vault-grant-v1|"),
      utf8Bytes(epoch.kid),
      tsBytes,
      tokenHash,
      utf8Bytes(`|${method.toUpperCase()}|${cleanPath}`),
    );
    const hkdfBase = await crypto.subtle.importKey(
      "raw",
      new Uint8Array(ss).buffer,
      "HKDF",
      false,
      ["deriveKey"],
    );
    const aeadKey = await crypto.subtle.deriveKey(
      {
        name: "HKDF",
        hash: "SHA-256",
        salt: new Uint8Array(0),
        info: new Uint8Array(concatBytes(utf8Bytes("dm-grant-aead-v1|"), aad)).buffer,
      },
      hkdfBase,
      { name: "AES-GCM", length: 256 },
      false,
      ["decrypt"],
    );
    const pt = new Uint8Array(
      await crypto.subtle.decrypt(
        {
          name: "AES-GCM",
          iv: new Uint8Array(nonce).buffer,
          additionalData: new Uint8Array(aad).buffer,
        },
        aeadKey,
        new Uint8Array(ct).buffer,
      ),
    );
    return pt[19];
  }

  afterEach(async () => {
    await clearVaultCustody();
    localStorage.clear();
  });

  it("the assistant's answer adds the private key only after the server asks for it, once", async () => {
    const { epoch, epochKp } = await setupUnlockedFamily();
    const needsPrivate = () => resp(428, { detail: { code: "vault_private_key_required", family_id: familyId } });
    const streamed = { ok: true, status: 200, headers: new Headers({ "content-type": "text/event-stream" }),
      body: new Response('data: {"type":"done","thread_id":"t1"}\n\n').body } as unknown as Response;
    const path = `/families/${familyId}/assistant/chat/stream`;
    const flags = (call: number) => extractGrantFlags(fetchMock.mock.calls[call][1] as RequestInit, epoch, epochKp, "POST", path);
    fetchMock.mockResolvedValueOnce(needsPrivate()).mockResolvedValueOnce(streamed);
    await expect(assistantChatStream(familyId, { question: "q" }, () => {})).resolves.toMatchObject({ thread_id: "t1" });
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(await flags(0)).toBe(0x00);
    expect(await flags(1)).toBe(0x01);

    fetchMock.mockReset();
    fetchMock.mockResolvedValue(needsPrivate());
    await expect(assistantChatStream(familyId, { question: "q" }, () => {})).rejects.toMatchObject({ status: 428 });
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("retries once with dk_private (flags & 0x01) on 428 vault_private_key_required and succeeds", async () => {
    const { epoch, epochKp } = await setupUnlockedFamily();
    fetchMock
      .mockResolvedValueOnce(
        resp(428, { detail: { code: "vault_private_key_required", family_id: familyId } }),
      )
      .mockResolvedValueOnce(resp(200, []));

    const out = await api.listMembers(familyId);
    expect(out).toEqual([]);
    expect(fetchMock).toHaveBeenCalledTimes(2);

    const path = `/families/${familyId}/members`;
    const firstFlags = await extractGrantFlags(
      fetchMock.mock.calls[0][1] as RequestInit,
      epoch,
      epochKp,
      "GET",
      path,
    );
    const retryFlags = await extractGrantFlags(
      fetchMock.mock.calls[1][1] as RequestInit,
      epoch,
      epochKp,
      "GET",
      path,
    );
    expect(firstFlags).toBe(0x00);
    expect(retryFlags & 0x01).toBe(0x01);
    expect(retryFlags & 0x02).toBe(0);
  });

  it("retries once with blind seeds (flags & 0x02) on 428 vault_pending_batches and succeeds", async () => {
    const { epoch, epochKp } = await setupUnlockedFamily();
    fetchMock
      .mockResolvedValueOnce(
        resp(428, { detail: { code: "vault_pending_batches", family_id: familyId } }),
      )
      .mockResolvedValueOnce(resp(200, []));

    const out = await api.listMembers(familyId);
    expect(out).toEqual([]);
    expect(fetchMock).toHaveBeenCalledTimes(2);

    const path = `/families/${familyId}/members`;
    const firstFlags = await extractGrantFlags(
      fetchMock.mock.calls[0][1] as RequestInit,
      epoch,
      epochKp,
      "GET",
      path,
    );
    const retryFlags = await extractGrantFlags(
      fetchMock.mock.calls[1][1] as RequestInit,
      epoch,
      epochKp,
      "GET",
      path,
    );
    expect(firstFlags).toBe(0x00);
    expect(retryFlags & 0x01).toBe(0);
    expect(retryFlags & 0x02).toBe(0x02);
  });

  it.each([
    ["an API key", "/me/api-tokens", () => api.createApiToken({ name: "Home Assistant", current_password: "", family_id: familyId, expires_in: "90d", read_only: true })],
    ["an AI assistant connection", "/me/mcp/tokens", () => api.createMcpToken({ family_id: familyId, name: "Claude Desktop", scope: "read", expires_in: "90d" })],
    ["an approved AI assistant", "/me/mcp/authorize/handle-1", () => api.decideMcpAuthorization("handle-1", { family_id: familyId, scope: "read", approve: true })],
  ])("sends %s the keys of the family its body names, and the seed when asked", async (_what, path, send) => {
    const { epoch, epochKp } = await setupUnlockedFamily();
    fetchMock
      .mockResolvedValueOnce(resp(428, { detail: { code: "vault_pending_batches", family_id: familyId } }))
      .mockResolvedValueOnce(resp(200, {}));
    await send();
    expect(fetchMock).toHaveBeenCalledTimes(2);
    const flags = await Promise.all(fetchMock.mock.calls.map(([, init]) =>
      extractGrantFlags(init as RequestInit, epoch, epochKp, "POST", path)));
    expect(flags).toEqual([0x00, 0x02]);
  });

  it("enforces family scoping on 428 vault_private_key_required with mismatched detail.family_id (no retry)", async () => {
    await setupUnlockedFamily();
    fetchMock.mockResolvedValueOnce(
      resp(428, { detail: { code: "vault_private_key_required", family_id: otherFamilyId } }),
    );

    await expect(api.listMembers(familyId)).rejects.toMatchObject({
      status: 428,
      message: expect.stringMatching(/different family/i),
    });
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("sends a dictated clip with the keys of its family, so the server can check the names it was given", async () => {
    const { epoch, epochKp } = await setupUnlockedFamily();
    fetchMock.mockResolvedValueOnce(resp(200, { text: "took metformin" }));
    await expect(api.transcribeAudio(familyId, new Blob(["audio"]), "Metformin")).resolves.toEqual({ text: "took metformin" });
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(await extractGrantFlags(fetchMock.mock.calls[0][1] as RequestInit, epoch, epochKp, "POST", "/voice/transcribe")).toBe(0x00);
  });

  it("answers each 428 once, carrying what was already sent, so a request that needs both gets both", async () => {
    const { epoch, epochKp } = await setupUnlockedFamily();
    fetchMock
      .mockResolvedValueOnce(resp(428, { detail: { code: "vault_private_key_required", family_id: familyId } }))
      .mockResolvedValueOnce(resp(428, { detail: { code: "vault_pending_batches", family_id: familyId } }))
      .mockResolvedValueOnce(resp(200, []));

    // The two codes were mutually exclusive: the second 428 failed the request outright.
    expect(await api.listMembers(familyId)).toEqual([]);
    expect(fetchMock).toHaveBeenCalledTimes(3);
    const path = `/families/${familyId}/members`;
    const flags = await Promise.all(fetchMock.mock.calls.map(([, init]) =>
      extractGrantFlags(init as RequestInit, epoch, epochKp, "GET", path)));
    // Standard key only; then + the private key; then + both ingest seeds (the private seed only
    // because the private key was asked for too).
    expect(flags).toEqual([0x00, 0x01, 0x07]);
  });

  it("never loops on a repeated 428: one re-send per code, then the refusal stands", async () => {
    await setupUnlockedFamily();
    fetchMock.mockResolvedValue(resp(428, { detail: { code: "vault_private_key_required", family_id: familyId } }));
    await expect(api.listMembers(familyId)).rejects.toMatchObject({ status: 428 });
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  describe("a dictated journal note (voice apply)", () => {
    const userId = "88888888-7777-6666-5555-444444444444";
    const memberId = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee";
    const occurredAt = "2026-11-30T23:30:00Z";
    // The server files the entry under the instant's day in the request's zone.
    const journalAction = { kind: "journal" as const, member_id: memberId, journal_text: "Spoken private diary entry", mood: 4, journal_tags: ["walk"], occurred_at: occurredAt, tz: "Europe/Berlin" };
    const day = "2026-12-01";
    const seal = { sealAuthorUserId: userId, sealMemberId: memberId };
    const sentAction = (call: number) => JSON.parse(String((fetchMock.mock.calls[call][1] as RequestInit).body)).actions[0];

    it("leaves as the day's WHOLE sealed prose, never as journal_text", async () => {
      await setupUnlockedFamily();
      await storeJournalKey(userId, new Uint8Array(32).fill(0x7a));
      const before = await encryptClientJournalText(userId, day, "Written this morning.", { familyId, memberId });
      fetchMock
        .mockResolvedValueOnce(resp(200, [{ id: "entry-1", member_id: memberId, entry_date: day, text: "", encrypted_text: before, author_user_id: userId, mood: 3, tags: [], record_ids: [] }]))
        .mockResolvedValueOnce(resp(200, { results: [], idempotent_replay: false }));

      await api.applyVoiceBatch(familyId, { actions: [journalAction] }, "idem-voice-1", seal);

      expect(fetchMock).toHaveBeenCalledTimes(2);
      const read = fetchUrl(fetchMock.mock.calls[0][0]);
      expect(read.pathname).toBe(`/api/families/${familyId}/journal-entries`);
      expect([read.searchParams.get("member_id"), read.searchParams.get("start"), read.searchParams.get("end")]).toEqual([memberId, day, day]);
      const sent = sentAction(1);
      expect("journal_text" in sent).toBe(false);
      expect(JSON.stringify(sent)).not.toContain("Spoken private diary entry");
      expect(b64uDecode(sent.encrypted_text)[0]).toBe(0x04);
      // The server cannot append to sealed prose, so the whole day is sent, bound to its day.
      expect(await decryptClientJournalText(userId, day, sent.encrypted_text))
        .toBe("Written this morning.\n\nSpoken private diary entry");
      expect([sent.occurred_at, sent.tz, sent.mood, sent.journal_tags]).toEqual([occurredAt, "Europe/Berlin", 4, ["walk"]]);
    });

    it("is refused, with nothing sent, when the day's sealed prose cannot be opened here", async () => {
      await setupUnlockedFamily();
      await storeJournalKey(userId, new Uint8Array(32).fill(0x7a));
      const foreign = await encryptClientJournalText(userId, day, "Sealed elsewhere.", { familyId, memberId });
      await clearVaultCustody(); // the journal key is gone; the server pin still marks custody
      fetchMock.mockResolvedValueOnce(resp(200, [{ id: "entry-1", member_id: memberId, entry_date: day, text: "", encrypted_text: foreign, author_user_id: userId, mood: null, tags: [], record_ids: [] }]));
      await expect(api.applyVoiceBatch(familyId, { actions: [journalAction] }, "idem-voice-2", seal))
        .rejects.toMatchObject({ status: 428, nothingSent: true, message: "Unlock your vault before saving private diary notes." });
      expect(fetchMock).toHaveBeenCalledTimes(1);
      expect((fetchMock.mock.calls[0][1] as RequestInit).method ?? "GET").toBe("GET");
    });

    it("is refused, with nothing sent, when the day holds words sealed for another journal", async () => {
      await setupUnlockedFamily();
      await storeJournalKey(userId, new Uint8Array(32).fill(0x7a));
      const row = async (place: { familyId: string; memberId: string }) => ({
        id: "entry-1", member_id: memberId, entry_date: day, text: "", author_user_id: userId, mood: null, tags: [], record_ids: [],
        encrypted_text: await encryptClientJournalText(userId, day, "Mine.", place),
        sealed_elsewhere: false, // the server does not decide this
      });
      const otherFamily = await row({ familyId: userId, memberId });
      const otherPerson = await row({ familyId, memberId: userId });
      const here = await row({ familyId, memberId });
      fetchMock.mockResolvedValueOnce(resp(200, [otherFamily, otherPerson, here]));
      expect((await api.listJournalEntries(familyId, memberId)).map((e) => [e.text, e.sealed_elsewhere]))
        .toEqual([["Mine.", true], ["Mine.", true], ["Mine.", false]]);
      fetchMock.mockResolvedValueOnce(resp(200, [otherFamily]));
      await expect(api.applyVoiceBatch(familyId, { actions: [journalAction] }, "idem-voice-6", seal))
        .rejects.toMatchObject({ nothingSent: true, message: JOURNAL_ELSEWHERE_COPY.dictated });
      expect(fetchMock).toHaveBeenCalledTimes(2);
    });

    it("is refused, with nothing sent, when the day's saved entry can't be opened", async () => {
      await setupUnlockedFamily();
      await storeJournalKey(userId, new Uint8Array(32).fill(0x7a));
      fetchMock.mockResolvedValueOnce(resp(200, [{ id: "entry-1", member_id: memberId, entry_date: day, text: "", author_user_id: userId, mood: null, tags: [], record_ids: [], updated_at: "r1", unreadable: "damaged" }]));
      await expect(api.applyVoiceBatch(familyId, { actions: [journalAction] }, "idem-voice-5", seal))
        .rejects.toMatchObject({ nothingSent: true, message: JOURNAL_UNREADABLE_COPY.refused });
      expect(fetchMock).toHaveBeenCalledTimes(1);
    });

    it("is refused when the journal key is unavailable, even with no other sign of custody", async () => {
      localStorage.clear(); // a passkey sign-in before the vault is open: no server pin, no key, no mark
      fetchMock.mockResolvedValue(resp(200, []));
      await expect(api.applyVoiceIntent(familyId, journalAction, seal))
        .rejects.toMatchObject({ status: 428, nothingSent: true });
      expect(fetchMock.mock.calls.every(([, init]) => ((init as RequestInit).method ?? "GET") === "GET")).toBe(true);
    });

    it("seals the note when the caller does not yet know whose journal is the login's own", async () => {
      await setupUnlockedFamily();
      await storeJournalKey(userId, new Uint8Array(32).fill(0x7a));
      fetchMock
        .mockResolvedValueOnce(resp(200, []))
        .mockResolvedValueOnce(resp(200, { results: [], idempotent_replay: false }));
      // The roster had not loaded (VoiceAssistantDialog passes `undefined`, never null, then).
      await api.applyVoiceBatch(familyId, { actions: [journalAction] }, "idem-voice-4", { sealAuthorUserId: userId, sealMemberId: undefined });
      const sent = sentAction(1);
      expect("journal_text" in sent).toBe(false);
      expect(JSON.stringify(sent)).not.toContain("Spoken private diary entry");
      expect(b64uDecode(sent.encrypted_text)[0]).toBe(0x04);
    });

    it("stays plain for someone else's (caregiver-shared) journal, and for a mood with no prose", async () => {
      await setupUnlockedFamily();
      await storeJournalKey(userId, new Uint8Array(32).fill(0x7a));
      fetchMock.mockResolvedValue(resp(200, { results: [], idempotent_replay: false }));
      const child = { ...journalAction, member_id: "ffffffff-0000-1111-2222-333333333333" };
      const moodOnly = { kind: "journal" as const, member_id: memberId, mood: 2, journal_tags: [] };
      await api.applyVoiceBatch(familyId, { actions: [child, moodOnly] }, "idem-voice-3", seal);
      expect(fetchMock).toHaveBeenCalledTimes(1);
      const actions = JSON.parse(String((fetchMock.mock.calls[0][1] as RequestInit).body)).actions;
      expect(actions).toEqual([child, moodOnly]);
    });
  });
});
