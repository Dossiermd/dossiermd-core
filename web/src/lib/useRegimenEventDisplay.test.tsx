import { StrictMode } from "react";
import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, ApiError, clearTokens, NetworkError, sessionEpoch } from "./api";
import { useRegimenEventDisplay, type RegimenDisplayScope } from "./useRegimenEventDisplay";
import type { CalendarEvent, Supplement } from "./types";

// TWIN: Android ui/RegimenDisplayTest.kt / iOS RegimenDisplayTests.swift (read ownership/denials).
vi.mock("./api", async importOriginal => ({
  ...await importOriginal<typeof import("./api")>(),
  clearTokens: vi.fn(), sessionEpoch: vi.fn(() => 1),
}));

const scope: RegimenDisplayScope = {
  userId: "user", familyId: "family", selfMemberId: "self", generation: 1, unlocked: true, countsOnly: false,
};
const item: Supplement = {
  id: "m1", member_id: "self", kind: "medication", name: "Zinnia private name",
  exclude_from_processing: true, dose: 7.5, dose_unit: "mg", active: false,
  frequency: "daily", is_course: false, course_complete: false, taken_today: false,
  doses_today: 0, reminder_times: [], nutrients: {}, days_remaining: null,
  started_on: "2026-09-01", ended_on: "2026-09-07", brand: null, form: null,
  timing: null, intake_timing: null, route: null, prescriber: null, source_url: null,
  notes: null, storage: null, supplement_class: null, code_system: null,
  unii_code: null, unii_display: null, target_per_day: 1, adherence_30d: null, reminder_event_id: "e1",
};
const event: CalendarEvent = {
  id: "e1", member_id: "self", supplement_id: "m1", event_type: "supplement",
  scheduled_for: "2026-09-07", status: "scheduled", title: "Medication reminder",
  reminder_days_before: 0, exclude_from_processing: false, record_id: null,
  scheduled_time: null, completed_on: null, recurrence_interval: null, recurrence_unit: null,
  recurrence_weekdays: null, recurrence_until: null, recurrence_count: null,
  notes: null, location: null, metric_type: null, custom_metric: null,
  questionnaire_key: null, created_at: "2026-09-01T00:00:00Z",
};
const neutral = { title: "Medication reminder", keptPrivate: false };
const named = { title: "Take Zinnia private name", keptPrivate: true };
function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; });
  // The red stub does not consume the pending read yet.
  void promise.catch(() => {});
  return { promise, resolve, reject };
}
beforeEach(() => {
  vi.mocked(sessionEpoch).mockReturnValue(1);
  vi.mocked(clearTokens).mockClear();
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

it("reads only self including stopped items, filters associations, and keeps raw DTOs unchanged", async () => {
  const rows = [item, { ...item, id: "other", member_id: "other" }];
  const before = JSON.stringify({ event, rows });
  const read = vi.spyOn(api, "listSupplements").mockResolvedValue(rows);
  const { result } = renderHook(() => useRegimenEventDisplay(scope));
  await waitFor(() => expect(result.current.display(event)).toEqual(named));
  expect(read).toHaveBeenCalledWith("family", { member_id: "self", include_inactive: true }, expect.any(AbortSignal));
  expect(result.current.display({ ...event, member_id: "other", supplement_id: "other" })).toEqual(neutral);
  expect(result.current.display({ ...event, supplement_id: "missing" })).toEqual(neutral);
  expect(JSON.stringify({ event, rows })).toBe(before);
  expect(JSON.stringify(localStorage)).not.toContain(item.name);
  expect(JSON.stringify(sessionStorage)).not.toContain(item.name);
});

describe.each([
  ["account", { userId: "new-user" }], ["family", { familyId: "new-family" }],
  ["self", { selfMemberId: "new-self" }], ["unlinked", { selfMemberId: null }],
  ["generation", { generation: 2 }], ["lock", { unlocked: false }], ["counts", { countsOnly: true }],
  ["regimen refresh", { refreshRevision: 1 }],
] as const)("%s boundary", (_label, change) => {
  it("withholds already-resolved names on the very next render", async () => {
    vi.spyOn(api, "listSupplements").mockResolvedValueOnce([item]).mockReturnValue(new Promise(() => {}));
    const rendered: string[] = [];
    const { result, rerender } = renderHook((current: RegimenDisplayScope) => {
      const read = useRegimenEventDisplay(current);
      rendered.push(read.display(event).title);
      return read;
    }, { initialProps: scope });
    await waitFor(() => expect(result.current.display(event)).toEqual(named));
    rendered.length = 0;
    rerender({ ...scope, ...change });
    expect(rendered.length).toBeGreaterThan(0);
    expect(rendered).not.toContain(named.title);
    expect(result.current.display(event)).toEqual(neutral);
  });

  it("cancels and rejects the previous owner's late completion", async () => {
    const pending = deferred<Supplement[]>();
    const read = vi.spyOn(api, "listSupplements").mockReturnValueOnce(pending.promise)
      .mockReturnValue(new Promise(() => {}));
    const { result, rerender } = renderHook(useRegimenEventDisplay, { initialProps: scope });
    expect(read).toHaveBeenCalledTimes(1);
    const signal = read.mock.calls[0][2];
    rerender({ ...scope, ...change });
    await act(async () => pending.resolve([item]));
    expect(signal?.aborted).toBe(true);
    expect(result.current.display(event)).toEqual(neutral);
  });

  it("never revives a retained callback after a scope round trip", async () => {
    const fresh = deferred<Supplement[]>();
    const read = vi.spyOn(api, "listSupplements").mockResolvedValueOnce([item])
      .mockReturnValue(new Promise(() => {}));
    const { result, rerender } = renderHook(useRegimenEventDisplay, { initialProps: scope });
    await waitFor(() => expect(result.current.display(event)).toEqual(named));
    const oldDisplay = result.current.display;
    rerender({ ...scope, ...change });
    expect(oldDisplay(event)).toEqual(neutral);
    read.mockReturnValueOnce(fresh.promise);
    rerender(scope);
    expect(result.current.display(event)).toEqual(neutral);
    expect(oldDisplay(event)).toEqual(neutral);
    await act(async () => fresh.resolve([{ ...item, name: "Fresh private name" }]));
    expect(result.current.display(event)).toEqual({ title: "Take Fresh private name", keptPrivate: true });
    expect(oldDisplay(event)).toEqual(neutral);
  });

  it.each([401, 403])("a retired %s denial cannot reject a scope after a round trip", async status => {
    const old = deferred<Supplement[]>();
    const read = vi.spyOn(api, "listSupplements").mockReturnValueOnce(old.promise)
      .mockReturnValue(new Promise(() => {}));
    const { result, rerender } = renderHook(useRegimenEventDisplay, { initialProps: scope });
    rerender({ ...scope, ...change });
    read.mockResolvedValueOnce([item]);
    rerender(scope);
    await waitFor(() => expect(result.current.display(event)).toEqual(named));
    await act(async () => old.reject(new ApiError(status, "denied", undefined, true)));
    expect(clearTokens).not.toHaveBeenCalled();
    expect(result.current.display(event)).toEqual(named);
    expect(result.current.error).toBe(false);
    expect(result.current.failure).toBeNull();
  });
});

it.each([{ selfMemberId: null }, { unlocked: false }, { countsOnly: true }])("does no private read for %s", change => {
  const read = vi.spyOn(api, "listSupplements");
  const { result } = renderHook(() => useRegimenEventDisplay({ ...scope, ...change }));
  expect(read).not.toHaveBeenCalled();
  expect(result.current.display(event)).toEqual(neutral);
});

it.each([
  [new NetworkError(), "connection"],
  [new ApiError(503, "unavailable", undefined, true), "server"],
  [new ApiError(401, "proxy refusal", undefined, false), "connection"],
  [new ApiError(403, "proxy refusal", undefined, false), "connection"],
] as const)("failure stays neutral and retry reloads: %s", async (error, kind) => {
  const read = vi.spyOn(api, "listSupplements").mockRejectedValueOnce(error).mockResolvedValueOnce([item]);
  const { result } = renderHook(() => useRegimenEventDisplay(scope));
  await waitFor(() => expect(result.current.error).toBe(true));
  expect(result.current.display(event)).toEqual(neutral);
  expect(clearTokens).not.toHaveBeenCalled();
  expect(result.current.failure).toEqual({ kind });
  act(() => result.current.retry());
  await waitFor(() => expect(result.current.display(event)).toEqual(named));
  expect(result.current.error).toBe(false);
  expect(result.current.failure).toBeNull();
  expect(read).toHaveBeenCalledTimes(2);
});

it.each([401, 403])("reports a current JSON %s denial without ending the browser session", async status => {
  vi.spyOn(api, "listSupplements").mockResolvedValueOnce([item])
    .mockRejectedValue(new ApiError(status, "not a member of this family", undefined, true));
  const { result } = renderHook(() => useRegimenEventDisplay(scope));
  await waitFor(() => expect(result.current.display(event)).toEqual(named));
  const oldDisplay = result.current.display;
  act(() => result.current.retry());
  await waitFor(() => expect(result.current.error).toBe(true));
  expect(clearTokens).not.toHaveBeenCalled();
  expect(result.current.failure).toEqual({ kind: "denied" });
  expect(result.current.display(event)).toEqual(neutral);
  expect(oldDisplay(event)).toEqual(neutral);
});

it("a stale denial cannot end a replacement session", async () => {
  const pending = deferred<Supplement[]>();
  vi.spyOn(api, "listSupplements").mockReturnValue(pending.promise);
  const { result } = renderHook(() => useRegimenEventDisplay(scope));
  vi.mocked(sessionEpoch).mockReturnValue(2);
  await act(async () => pending.reject(new ApiError(403, "denied", undefined, true)));
  expect(clearTokens).not.toHaveBeenCalled();
  expect(result.current.display(event)).toEqual(neutral);
  expect(result.current.failure).toBeNull();
});

it("a retained display callback cannot name a retired session before its owner rerenders", async () => {
  vi.spyOn(api, "listSupplements").mockResolvedValue([item]);
  const { result } = renderHook(() => useRegimenEventDisplay(scope));
  await waitFor(() => expect(result.current.display(event)).toEqual(named));
  const display = result.current.display;
  vi.mocked(sessionEpoch).mockReturnValue(2);
  expect(display(event)).toEqual(neutral);
});

it("retry clears a known item immediately and a missing reread never revives it", async () => {
  const pending = deferred<Supplement[]>();
  vi.spyOn(api, "listSupplements").mockResolvedValueOnce([item]).mockReturnValueOnce(pending.promise);
  const { result } = renderHook(() => useRegimenEventDisplay(scope));
  await waitFor(() => expect(result.current.display(event)).toEqual(named));
  const oldDisplay = result.current.display;
  act(() => result.current.retry());
  expect(result.current.display(event)).toEqual(neutral);
  expect(oldDisplay(event)).toEqual(neutral);
  await act(async () => pending.resolve([]));
  expect(result.current.display(event)).toEqual(neutral);
});

it("unmount aborts and a later mount has to read again", async () => {
  const read = vi.spyOn(api, "listSupplements").mockResolvedValueOnce([item]).mockReturnValue(new Promise(() => {}));
  const first = renderHook(() => useRegimenEventDisplay(scope));
  await waitFor(() => expect(first.result.current.display(event)).toEqual(named));
  const oldDisplay = first.result.current.display;
  first.unmount();
  expect(read.mock.calls[0][2]?.aborted).toBe(true);
  expect(oldDisplay(event)).toEqual(neutral);
  const next = renderHook(() => useRegimenEventDisplay(scope));
  expect(next.result.current.display(event)).toEqual(neutral);
  expect(read).toHaveBeenCalledTimes(2);
});

it("survives StrictMode effect replay without reviving the retired read", async () => {
  const old = deferred<Supplement[]>();
  vi.spyOn(api, "listSupplements").mockReturnValueOnce(old.promise).mockResolvedValueOnce([item]);
  const { result } = renderHook(() => useRegimenEventDisplay(scope), { wrapper: StrictMode });
  await waitFor(() => expect(result.current.display(event)).toEqual(named));
  await act(async () => old.resolve([{ ...item, name: "Stale response" }]));
  expect(result.current.display(event)).toEqual(named);
});
