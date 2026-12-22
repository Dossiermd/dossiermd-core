// The client half of form idempotency: one Idempotency-Key per create intent, reused on every retry
// of that intent, so a retry after a lost response replays the first write instead of adding a
// second row.
import { describe, expect, it, vi } from "vitest";
import { act, renderHook } from "@testing-library/react";
import { dropsCreateKey, editAttemptKey, newIdempotencyKey, useCreateKey, useCreateKeys } from "@/lib/idempotency";

// The server's grammar (app/services/idempotency.py `_KEY_RE`). A key outside it is ignored —
// the create then fails OPEN, silently un-keyed.
const SERVER_KEY_RE = /^[A-Za-z0-9_-]{8,64}$/;

describe("newIdempotencyKey", () => {
  it("matches the server's key grammar", () => {
    for (let i = 0; i < 50; i++) expect(newIdempotencyKey()).toMatch(SERVER_KEY_RE);
  });

  it("is fresh every time", () => {
    const keys = new Set(Array.from({ length: 200 }, () => newIdempotencyKey()));
    expect(keys.size).toBe(200);
  });

  it("does not need a secure context (crypto.randomUUID is absent on plain http)", () => {
    // A self-hoster serving the SPA over plain http on a LAN has no `randomUUID`.
    const spy = vi.spyOn(crypto, "randomUUID").mockImplementation(() => {
      throw new TypeError("crypto.randomUUID is not a function");
    });
    try {
      expect(newIdempotencyKey()).toMatch(SERVER_KEY_RE);
    } finally {
      spy.mockRestore();
    }
  });
});

// One key per exact edit body. The SAME three vectors pin the twins: Android
// ui/FormWriteState.kt `editAttemptKey` ↔ iOS UI/WriteSubmit.swift `editAttemptKey`.
describe("editAttemptKey", () => {
  const BODY = '{"name":"Metformin","supply":{"on_hand":20}}';

  it("(1) no pending attempt: a fresh key", () => {
    const sent = editAttemptKey(null, BODY);
    expect(sent.key).toMatch(SERVER_KEY_RE);
    expect(sent.body).toBe(BODY);
  });

  it("(2) a pending attempt with the identical body: the same key", () => {
    const pending = { key: "pendingkey0001", body: BODY };
    expect(editAttemptKey(pending, BODY)).toEqual({ key: "pendingkey0001", body: BODY });
  });

  it("(3) a pending attempt with a different body: a fresh key, never the pending one", () => {
    const pending = { key: "pendingkey0001", body: BODY };
    const changed = '{"name":"Metformin","supply":{"on_hand":21}}';
    const sent = editAttemptKey(pending, changed);
    expect(sent.key).toMatch(SERVER_KEY_RE);
    expect(sent.key).not.toBe(pending.key);
    expect(sent.body).toBe(changed);
  });
});

describe("useCreateKey", () => {
  it("is stable across renders and retries until reset()", () => {
    const { result, rerender } = renderHook(() => useCreateKey());
    const first = result.current.get();
    expect(first).toMatch(SERVER_KEY_RE);
    rerender();
    expect(result.current.get()).toBe(first); // the retry after a NetworkError
    act(() => result.current.reset()); // the create landed — the next submit is a new intent
    const second = result.current.get();
    expect(second).toMatch(SERVER_KEY_RE);
    expect(second).not.toBe(first);
    expect(result.current.get()).toBe(second);
  });

  it("returns the same handle every render (safe in dependency arrays)", () => {
    const { result, rerender } = renderHook(() => useCreateKey());
    const handle = result.current;
    rerender();
    expect(result.current).toBe(handle);
  });

  it("gives separate forms separate keys", () => {
    const a = renderHook(() => useCreateKey()).result.current.get();
    const b = renderHook(() => useCreateKey()).result.current.get();
    expect(a).not.toBe(b);
  });
});

// Only an answer that no retry under the key can get past spends it. Everything else —
// including a 4xx an edge proxy or a pre-reservation guard raised — keeps it, because an earlier
// attempt whose response was lost may already have committed the create.
describe("dropsCreateKey", () => {
  it("dropsCreateKeyOnlyOn404And409", () => {
    const keeps: unknown[] = [
      new Error("no status"), // NetworkError / deadline
      { status: 408 },
      { status: 429 },
      { status: 422 },
      { status: 403 },
      { status: 500 },
      // A proxy's page with these statuses is not DossierMD's answer about the write.
      { status: 404 },
      { status: 409 },
      { status: 409, isApiResponse: false },
      new TypeError("Failed to fetch"),
      null,
    ];
    for (const err of keeps) expect(dropsCreateKey(err)).toBe(false);
    expect(dropsCreateKey({ status: 404, isApiResponse: true })).toBe(true);
    expect(dropsCreateKey({ status: 409, isApiResponse: true })).toBe(true);
  });
});

describe("useCreateKeys", () => {
  it("useCreateKeysKeepsOneKeyPerTargetUntilReset", () => {
    const { result, rerender } = renderHook(() => useCreateKeys());
    const handle = result.current;
    const a = result.current.get("mum:row-1");
    expect(a).toMatch(SERVER_KEY_RE);
    expect(result.current.get("mum:row-1")).toBe(a); // the retry on the same row
    const b = result.current.get("mum:row-2");
    expect(b).toMatch(SERVER_KEY_RE);
    expect(b).not.toBe(a);
    act(() => result.current.reset("mum:row-1")); // row 1's create landed
    const a2 = result.current.get("mum:row-1");
    expect(a2).toMatch(SERVER_KEY_RE);
    expect(a2).not.toBe(a);
    expect(result.current.get("mum:row-2")).toBe(b); // the other row keeps its key
    rerender();
    expect(result.current).toBe(handle);
    expect(result.current.get("mum:row-2")).toBe(b);
  });
});
