import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError, LOCAL_PHI_CLEARED_EVENT, sessionEpoch } from "@/lib/api";
import { adoptRetainedWriteScope, isEventMoved, LocalWriteRefusal, PartialWriteRefusal, useFormWrite, type CapabilityWriteOwner, type WriteAck, type WriteOwner } from "@/lib/useFormWrite";
import moved from "../../../tests/fixtures/event_moved_v1.json";

const session = vi.hoisted(() => ({ epoch: 1 }));
vi.mock("@/lib/api", () => ({
  sessionEpoch: () => session.epoch,
  LOCAL_PHI_CLEARED_EVENT: "dm-local-phi-cleared",
  ApiError: class extends Error {
    constructor(public status: number, message: string, public detail?: unknown, public isApiResponse = false) { super(message); }
  },
}));

const NOW = Date.parse("2026-10-16T12:00:00Z");
const HORIZON = 6 * 86_400_000;
const body = () => ({ member_id: "m1", value: 72.5, measured_at: "2026-10-16T08:15:00Z", notes: "Fictional", nested: { tags: ["original"] } });
const owner = (): WriteOwner => ({ epoch: sessionEpoch(), userId: "u1", familyId: "f1", subjectId: "m1", endpoint: "measurements" });
function setup(send = vi.fn().mockRejectedValue(new Error("response lost"))) {
  const time = { wall: NOW, mono: 1000 };
  const clock = { wallMs: () => time.wall, monotonicMs: () => time.mono };
  const onAcknowledged = vi.fn();
  const hook = renderHook(({ scope }) => useFormWrite<ReturnType<typeof body>, { id: string }>({ owner: scope, send, clock, onAcknowledged }), { initialProps: { scope: owner() } });
  return { ...hook, send, time, onAcknowledged };
}
beforeEach(() => { session.epoch = 1; });
afterEach(cleanup);

describe("a sharing proof that was declined or refused", () => {
  const declined = () => new ApiError(428, "Sharing cancelled.");

  it("shows its own sentence, leaves the form editable and keeps the key", async () => {
    const { result, send } = setup(vi.fn().mockRejectedValueOnce(declined()).mockResolvedValueOnce({ outcome: "confirmed", result: { id: "r" } }));
    await act(async () => { await result.current.submit(body()); });
    expect(result.current.error).toBe("Sharing cancelled.");
    expect(result.current.phase).toBe("failed");
    expect(result.current.editsLocked).toBe(false);
    expect(result.current.canRetry).toBe(true);
    const key = result.current.snapshot!.key;
    await act(async () => { await result.current.retry(); });
    expect(send).toHaveBeenCalledTimes(2);
    expect(send.mock.calls[1][0].key).toBe(key);
    expect(result.current.phase).toBe("confirmed");
  });

  it("sends an edit made after it, under the same key", async () => {
    const { result, send } = setup(vi.fn().mockRejectedValueOnce(declined()).mockResolvedValueOnce({ outcome: "confirmed", result: { id: "r" } }));
    await act(async () => { await result.current.submit(body()); });
    const key = result.current.snapshot!.key;
    const edited = { ...body(), notes: "Corrected" };
    act(() => result.current.correct(edited));
    await act(async () => { await result.current.submit(edited); });
    expect(send.mock.calls[1][0].key).toBe(key);
    expect(send.mock.calls[1][0].body.notes).toBe("Corrected");
  });
});

describe("multipart and capability adoption", () => {
  const capability = (): CapabilityWriteOwner => ({ realm: "capability", epoch: 0, scopeId: "mounted-intake", endpoint: "/capabilities/intake/submit" });
  const reviewCopy = {
    spent: "Ask the sender to check pending submissions before trying again.",
    expired: "This attempt is too old. Ask the sender to check pending submissions.",
  };

  it("retains actual immutable upload bytes and metadata across a lost response", async () => {
    const bytes = new Uint8Array([1, 2, 3]);
    const file = new File([bytes], "fictional.bin", { type: "application/octet-stream", lastModified: NOW });
    const blob = new Blob([bytes], { type: "image/png" });
    const input = { parts: [{ file, blob, field: "file" }], fields: { password: "fictional", tags: ["original"] } };
    const send = vi.fn().mockRejectedValue(new Error("response lost"));
    const { result } = renderHook(() => useFormWrite<typeof input, never>({ owner: owner(), send }));
    await act(async () => { await result.current.submit(input); });
    const original = result.current.snapshot!;
    expect(original.body.parts[0].file).toBe(file);
    expect(original.body.parts[0].blob).toBe(blob);
    bytes[0] = 99;
    input.parts[0] = { file: new File([bytes], "replacement.bin"), blob: new Blob([bytes]), field: "replacement" };
    input.fields.tags.push("changed");
    await act(async () => { await result.current.retry(); });
    expect(send.mock.calls[1][0]).toBe(original);
    expect(original.body.parts[0].field).toBe("file");
    expect(original.body.parts[0].file.name).toBe("fictional.bin");
    expect(original.body.parts[0].file.type).toBe("application/octet-stream");
    expect(original.body.parts[0].file.lastModified).toBe(NOW);
    expect(original.body.fields.tags).toEqual(["original"]);
    const read = (value: Blob) => new Promise<number[]>((resolve) => {
      const reader = new FileReader();
      reader.onload = () => resolve(Array.from(new Uint8Array(reader.result as ArrayBuffer)));
      reader.readAsArrayBuffer(value);
    });
    expect(await read(original.body.parts[0].file)).toEqual([1, 2, 3]);
    expect(await read(original.body.parts[0].blob)).toEqual([1, 2, 3]);
    expect(Object.isFrozen(original.body.parts)).toBe(true);
    expect(result.current.editsLocked).toBe(true);
  });

  it("retries a public scope without an invented authenticated session", async () => {
    const send = vi.fn().mockRejectedValueOnce(new Error("lost")).mockResolvedValue({ outcome: "confirmed", result: { ok: true } });
    const input = { token: "fictional-token", password: "fictional-password", answers: { notes: "café" } };
    const { result } = renderHook(() => useFormWrite<typeof input, { ok: boolean }, CapabilityWriteOwner>({ owner: capability(), send }));
    await act(async () => { await result.current.submit(input); });
    expect(send).toHaveBeenCalledTimes(1);
    const first = result.current.snapshot!;
    session.epoch++;
    input.answers.notes = "changed";
    await act(async () => { await result.current.retry(); });
    expect(send.mock.calls[1][0]).toBe(first);
    expect(first.body.answers.notes).toBe("café");
    expect(result.current.phase).toBe("confirmed");
  });

  it.each(["scopeId", "endpoint", "epoch"] as const)("replacement capability %s suppresses an old result", async (field) => {
    let finish!: (ack: WriteAck<string>) => void;
    const send = vi.fn(() => new Promise<WriteAck<string>>((resolve) => { finish = resolve; }));
    const onAcknowledged = vi.fn();
    const { result, rerender } = renderHook(({ scope }) => useFormWrite<string, string, CapabilityWriteOwner>({ owner: scope, send, onAcknowledged }), { initialProps: { scope: capability() } });
    act(() => { void result.current.submit("fictional answers"); });
    expect(send).toHaveBeenCalledTimes(1);
    rerender({ scope: { ...capability(), [field]: field === "epoch" ? 1 : "replacement" } });
    await act(async () => { finish({ outcome: "confirmed", result: "old" }); });
    expect(result.current.snapshot).toBeNull();
    expect(result.current.result).toBeNull();
    expect(onAcknowledged).not.toHaveBeenCalled();
  });

  it.each(["unmount", "global clear"])("clears capability details on %s", async (action) => {
    let finish!: (ack: WriteAck<string>) => void;
    const send = vi.fn(() => new Promise<WriteAck<string>>((resolve) => { finish = resolve; }));
    const onAcknowledged = vi.fn();
    const { result, unmount } = renderHook(() => useFormWrite<string, string, CapabilityWriteOwner>({ owner: capability(), send, onAcknowledged }));
    act(() => { void result.current.submit("fictional answers"); });
    expect(send).toHaveBeenCalledTimes(1);
    act(() => { if (action === "unmount") unmount(); else window.dispatchEvent(new Event(LOCAL_PHI_CLEARED_EVENT)); });
    await act(async () => { finish({ outcome: "confirmed", result: "old" }); });
    expect(onAcknowledged).not.toHaveBeenCalled();
    if (action === "global clear") expect(result.current.snapshot).toBeNull();
  });

  it.each(["six days", "rollback", "missing age"])("parks capability %s with sender-review guidance", async (reason) => {
    let wall = NOW;
    const send = vi.fn().mockRejectedValue(new Error("lost"));
    const { result } = renderHook(() => useFormWrite<string, never, CapabilityWriteOwner>({ owner: capability(), send, reviewCopy, clock: { wallMs: () => wall, monotonicMs: () => 1000 } }));
    await act(async () => { await result.current.submit("fictional answers"); });
    expect(send).toHaveBeenCalledTimes(1);
    wall = reason === "six days" ? NOW + HORIZON : reason === "rollback" ? NOW - 1 : NaN;
    await act(async () => { await result.current.retry(); });
    expect(send).toHaveBeenCalledTimes(1);
    expect(result.current.phase).toBe("parked");
    expect(result.current.error).toBe(reviewCopy.expired);
    expect(result.current.canRetry).toBe(false);
  });

  it.each([404, 409])("uses public review guidance for spent %s", async (status) => {
    const send = vi.fn().mockRejectedValue(new ApiError(status, "spent", undefined, true));
    const { result } = renderHook(() => useFormWrite<string, never, CapabilityWriteOwner>({ owner: capability(), send, reviewCopy }));
    await act(async () => { await result.current.submit("fictional answers"); });
    expect(result.current.error).toBe(reviewCopy.spent);
    expect(result.current.canRetry).toBe(false);
  });

  it.each([false, true])("retires an acknowledged create and contains a post-ACK callback failure (async=%s)", async (asyncCallback) => {
    const send = vi.fn().mockResolvedValue({ outcome: "confirmed", result: { id: "saved" } });
    const failure = new Error("cache refresh failed");
    const { result } = renderHook(() => useFormWrite({ owner: owner(), send, onAcknowledged: () => { if (asyncCallback) return Promise.reject(failure); throw failure; } }));
    await act(async () => { await expect(result.current.submit(body())).resolves.toBeUndefined(); });
    expect(result.current.phase).toBe("confirmed");
    expect(result.current.snapshot).toBeNull();
    expect(result.current.canRetry).toBe(false);
    await act(async () => { await result.current.retry(); });
    expect(send).toHaveBeenCalledTimes(1);
  });
});

describe("useFormWrite", () => {
  it.each([404, 409])("a proxy's %s page keeps the key and offers Retry", async (status) => {
    const { result, send } = setup(vi.fn().mockRejectedValueOnce(new ApiError(status, "<html>")).mockResolvedValue({ outcome: "confirmed", result: { id: "saved" } }));
    await act(async () => { await result.current.submit(body()); });
    expect(result.current.canRetry).toBe(true);
    expect(result.current.editsLocked).toBe(true);
    expect(result.current.error).toContain("We couldn't confirm whether this was saved");
    await act(async () => { await result.current.retry(); });
    expect(send.mock.calls[1][0]).toEqual(send.mock.calls[0][0]);
    expect(result.current.phase).toBe("confirmed");
  });

  it("accepts the first submission after StrictMode replays mount effects", async () => {
    const send = vi.fn().mockResolvedValue({ outcome: "confirmed", result: { id: "saved" } });
    const clock = { wallMs: () => NOW, monotonicMs: () => 1000 };
    const { result } = renderHook(() => useFormWrite({ owner: owner(), send, clock }), {
      reactStrictMode: true,
    });
    await act(async () => { await result.current.submit(body()); });
    expect(send).toHaveBeenCalledTimes(1);
    expect(result.current.phase).toBe("confirmed");
  });

  it("retries the frozen body/key and guards double Enter synchronously", async () => {
    let finish!: (ack: WriteAck<{ id: string }>) => void;
    const send = vi.fn().mockRejectedValueOnce(new Error("response lost"))
      .mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }));
    const { result } = setup(send);
    const input = body();
    await act(async () => { await result.current.submit(input); });
    const first = send.mock.calls[0][0];
    expect(result.current.phase).toBe("unknown");
    expect(result.current.editsLocked).toBe(true);
    input.value = 99;
    input.nested.tags.push("edited");
    expect(Object.isFrozen(first)).toBe(true);
    expect(Object.isFrozen(first.owner)).toBe(true);
    expect(Object.isFrozen(first.body.nested.tags)).toBe(true);
    act(() => { void result.current.retry(); void result.current.retry(); void result.current.submit(body()); });
    expect(send).toHaveBeenCalledTimes(2);
    expect(send.mock.calls[1][0]).toBe(first);
    expect(first.body).toEqual(body());
    await act(async () => { finish({ outcome: "confirmed", result: { id: "saved-1" } }); });
    expect(result.current.phase).toBe("confirmed");
    expect(result.current.snapshot).toBeNull();
    expect(result.current.result).toEqual({ id: "saved-1" });
  });

  it("guards double submit before any rerender", async () => {
    let finish!: (ack: WriteAck<{ id: string }>) => void;
    const { result, send } = setup(vi.fn(() => new Promise((resolve) => { finish = resolve; })));
    act(() => { void result.current.submit(body()); void result.current.submit(body()); });
    expect(send).toHaveBeenCalledTimes(1);
    expect(result.current.busy).toBe(true);
    await act(async () => { finish({ outcome: "confirmed", result: { id: "one" } }); });
  });

  it("validation_keeps_details_and_key", async () => {
    const detail = [{ loc: ["body", "value"], msg: "Check value", type: "value_error" }];
    const { result, send } = setup(vi.fn().mockRejectedValueOnce(new ApiError(422, "unsafe raw input", detail, true)).mockResolvedValue({ outcome: "confirmed", result: { id: "saved" } }));
    await act(async () => { await result.current.submit(body()); });
    const first = result.current.snapshot!;
    expect(result.current.error).toBe("Check the highlighted details and try again.");
    expect(result.current.fieldErrors).toEqual(detail);
    expect(result.current.editsLocked).toBe(false);
    act(() => { result.current.correct({ ...body(), value: 73 }); });
    expect(result.current.phase).toBe("editing");
    await act(async () => { await result.current.submit({ ...body(), value: 73 }); });
    expect(send.mock.calls[1][0].key).toBe(first.key);
    expect(send.mock.calls[1][0].capturedAtMs).toBe(first.capturedAtMs);
    expect(send.mock.calls[1][0].body.value).toBe(73);
  });

  // A definite refusal that stored nothing (a sender's
  // LocalWriteRefusal, or what a form's `correctable` names) reopens the form under the same key.
  it("a_definite_refusal_is_correctable_under_the_same_key", async () => {
    for (const failure of [new LocalWriteRefusal("Fictional refusal"), new ApiError(413, "too big")]) {
      const send = vi.fn().mockRejectedValueOnce(failure).mockResolvedValue({ outcome: "confirmed", result: { id: "saved" } });
      const { result } = renderHook(() => useFormWrite<ReturnType<typeof body>, { id: string }>({
        owner: owner(), send, correctable: (f) => (f as { status?: number }).status === 413 }));
      await act(async () => { await result.current.submit(body()); });
      const first = result.current.snapshot!;
      expect(result.current.phase).toBe("failed");
      expect(result.current.editsLocked).toBe(false);
      if (failure instanceof LocalWriteRefusal) expect(result.current.error).toMatch(/^Fictional refusal /);
      act(() => { result.current.correct({ ...body(), value: 73 }); });
      await act(async () => { await result.current.submit({ ...body(), value: 73 }); });
      expect(send.mock.calls[1][0].key).toBe(first.key);
      expect(send.mock.calls[1][0].body.value).toBe(73);
      cleanup();
    }
  });

  // A 503 the form names as definite (an upload refused by the document parser's admission
  // lane) stored nothing: it reads as a refusal, never as "we couldn't confirm".
  it("a_definite_5xx_refusal_is_failed_not_unknown", async () => {
    const refused = new ApiError(503, "Document processing is unavailable. Please try again.");
    const send = vi.fn().mockRejectedValueOnce(refused).mockResolvedValue({ outcome: "confirmed", result: { id: "saved" } });
    const { result } = renderHook(() => useFormWrite<ReturnType<typeof body>, { id: string }>({
      owner: owner(), send, correctable: (f) => f === refused, failureMessage: (f) => (f as Error).message }));
    await act(async () => { await result.current.submit(body()); });
    expect(result.current.phase).toBe("failed");
    expect(result.current.editsLocked).toBe(false);
    expect(result.current.error).toMatch(/^Document processing is unavailable\. Please try again\. /);
    expect(result.current.error).not.toMatch(/couldn't confirm/i);
  });

  it("a_definite_5xx_refusal_after_a_lost_answer_stays_unknown", async () => {
    const refused = new ApiError(503, "Document processing is unavailable. Please try again.");
    const send = vi.fn().mockRejectedValueOnce(new Error("lost")).mockRejectedValue(refused);
    const { result } = renderHook(() => useFormWrite<ReturnType<typeof body>, { id: string }>({
      owner: owner(), send, correctable: (f) => f === refused }));
    await act(async () => { await result.current.submit(body()); });
    await act(async () => { await result.current.retry(); });
    // The lost first answer may have stored the upload: a later refusal proves nothing about it.
    expect(result.current.phase).toBe("unknown");
    expect(result.current.editsLocked).toBe(true);
  });

  it("unknown_then_validation_never_unlocks_old_attempt", async () => {
    const { result, send } = setup(vi.fn().mockRejectedValueOnce(new Error("lost"))
      .mockRejectedValue(new ApiError(422, "invalid", { field: "value" })));
    await act(async () => { await result.current.submit(body()); });
    const original = result.current.snapshot;
    await act(async () => { await result.current.retry(); });
    expect(result.current.phase).toBe("unknown");
    expect(result.current.editsLocked).toBe(true);
    act(() => { result.current.correct({ ...body(), value: 99 }); });
    await act(async () => { await result.current.submit({ ...body(), value: 99 }); });
    expect(send).toHaveBeenCalledTimes(2);
    expect(result.current.snapshot).toBe(original);
    expect(result.current.canRetry).toBe(true);
  });

  it.each([429, 500, 503])("rate_limit_and_5xx_keep_key (%s)", async (status) => {
    const { result, send } = setup(vi.fn().mockRejectedValue(new ApiError(status, "raw server message", undefined, true)));
    await act(async () => { await result.current.submit(body()); });
    const snapshot = result.current.snapshot;
    expect(result.current.phase).toBe(status === 429 ? "failed" : "unknown");
    expect(result.current.error).toBe(status === 429 ? "Too many requests. Wait a moment and retry." : "We couldn't confirm whether this was saved. Your details are still here.");
    expect(result.current.canRetry).toBe(true);
    await act(async () => { await result.current.retry(); });
    expect(send.mock.calls[1][0]).toBe(snapshot);
    expect(result.current.failureRevision).toBe(2);
  });

  // TWIN: Android FormWriteDeadlineTest / iOS WriteSubmitTests `onlyAnAttemptThatMayBeStoredIsUnconfirmed`.
  it.each([403, 409, 422])("is unconfirmed only while the attempt may be stored (%s)", async (status) => {
    const refused = new ApiError(status, "refused", undefined, true);
    const send = vi.fn().mockRejectedValueOnce(refused).mockRejectedValueOnce(new Error("lost")).mockRejectedValueOnce(refused);
    const { result } = setup(send);
    expect(result.current.unconfirmed).toBe(false);
    let sent!: Promise<void>;
    act(() => { sent = result.current.submit(body()); });
    expect(result.current.unconfirmed).toBe(true);
    await act(() => sent);
    expect(result.current).toMatchObject({ phase: "failed", unconfirmed: false });
    if (status === 409) return; // a spent key is never sent again
    await act(async () => { await result.current.retry(); });
    expect(result.current.unconfirmed).toBe(true);
    await act(async () => { await result.current.retry(); });
    expect(result.current.unconfirmed).toBe(true); // a refusal says nothing about the lost answer
  });

  it("stays unconfirmed when the Retry of a partly stored attempt is refused", async () => {
    const { result } = setup(vi.fn().mockRejectedValueOnce(new PartialWriteRefusal("part"))
      .mockRejectedValue(new ApiError(429, "refused", undefined, true)));
    await act(async () => { await result.current.submit(body()); });
    expect(result.current.unconfirmed).toBe(true);
    await act(async () => { await result.current.retry(); });
    expect(result.current.unconfirmed).toBe(true);
    act(() => { result.current.clear(); });
    expect(result.current.unconfirmed).toBe(false);
  });

  it("shows the shared copy for a moved event, which proves that a lost attempt stored nothing", async () => {
    const send = vi.fn().mockRejectedValueOnce(new Error("lost"))
      .mockRejectedValueOnce(new ApiError(moved.status, "moved", moved.detail, true));
    const { result } = setup(send);
    await act(async () => { await result.current.submit(body()); });
    expect(result.current.phase).toBe("unknown");
    await act(async () => { await result.current.retry(); });
    expect(result.current).toMatchObject({ phase: "failed", error: moved.detail.message, canRetry: false, unconfirmed: false });
    act(() => { result.current.startNewAfterReview(); });
    expect(result.current.snapshot).toBeNull();
    // Only DossierMD's own answer with this code: a gateway's page says nothing about the write.
    expect(isEventMoved(new ApiError(409, "moved", moved.detail))).toBe(false);
    expect(isEventMoved(new ApiError(409, "spent", undefined, true))).toBe(false);
  });

  it.each([404, 409])("spent_key_requires_deliberate_new_attempt (%s)", async (status) => {
    const { result, send } = setup(vi.fn().mockRejectedValue(new ApiError(status, "spent", undefined, true)));
    await act(async () => { await result.current.submit(body()); });
    const original = result.current.snapshot!;
    expect(result.current.error).toBe("This attempt can't be retried. Check your saved history before starting a new entry.");
    expect(result.current.canRetry).toBe(false);
    await act(async () => { await result.current.retry(); await result.current.submit(body()); });
    expect(send).toHaveBeenCalledTimes(1);
    expect(result.current.snapshot).toBe(original);
    act(() => { result.current.startNewAfterReview(); });
    expect(result.current.phase).toBe("editing");
    await act(async () => { await result.current.submit(body()); });
    expect(send.mock.calls[1][0].key).not.toBe(original.key);
  });

  it.each(["epoch", "userId", "familyId", "subjectId", "endpoint"] as const)("owner_change_cuts_publication (%s)", async (field) => {
    let finish!: (ack: WriteAck<{ id: string }>) => void;
    const { result, rerender, onAcknowledged } = setup(vi.fn(() => new Promise((resolve) => { finish = resolve; })));
    act(() => { void result.current.submit(body()); });
    const scope = { ...owner(), [field]: field === "epoch" ? 2 : "replacement" };
    rerender({ scope });
    expect(result.current.snapshot).toBeNull();
    await act(async () => { finish({ outcome: "confirmed", result: { id: "old" } }); });
    expect(result.current.phase).toBe("editing");
    expect(result.current.result).toBeNull();
    expect(result.current.error).toBeNull();
    expect(onAcknowledged).not.toHaveBeenCalled();
  });

  // TWIN: Android CreateFormMemoryTest.aPersonSwitchHidesAndReturnRestoresTheSameAttempt
  // / iOS EpisodesPersonSwitchTests.
  it("a person switch hides an unresolved attempt and returning restores it with the same key", async () => {
    const { result, rerender, send } = setup();
    await act(async () => { await result.current.submit(body()); });
    const original = result.current.snapshot!;
    expect(result.current.phase).toBe("unknown");
    rerender({ scope: { ...owner(), subjectId: "m2" } });
    expect(result.current.snapshot).toBeNull();
    expect(result.current.error).toBeNull();
    expect(result.current.editsLocked).toBe(false);
    rerender({ scope: owner() });
    expect(result.current.snapshot).toBe(original);
    expect(result.current.phase).toBe("unknown");
    expect(result.current.editsLocked).toBe(true);
    expect(result.current.canRetry).toBe(true);
    send.mockResolvedValueOnce({ outcome: "confirmed", result: { id: "saved-1" } });
    await act(async () => { await result.current.retry(); });
    expect(send).toHaveBeenCalledTimes(2);
    expect(send.mock.calls[1][0]).toBe(original);
    expect(send.mock.calls[1][0].key).toBe(send.mock.calls[0][0].key);
    expect(result.current.phase).toBe("confirmed");
  });

  it("an attempt in flight at a person switch returns as unknown, never as a silent success", async () => {
    let finish!: (ack: WriteAck<{ id: string }>) => void;
    const { result, rerender, onAcknowledged } = setup(vi.fn(() => new Promise((resolve) => { finish = resolve; })));
    act(() => { void result.current.submit(body()); });
    const original = result.current.snapshot!;
    rerender({ scope: { ...owner(), subjectId: "m2" } });
    await act(async () => { finish({ outcome: "confirmed", result: { id: "late" } }); });
    expect(onAcknowledged).not.toHaveBeenCalled();
    rerender({ scope: owner() });
    expect(result.current.snapshot).toBe(original);
    expect(result.current.phase).toBe("unknown");
    expect(result.current.error).toBe("We couldn't confirm whether this was saved. Your details are still here.");
    expect(result.current.canRetry).toBe(true);
  });

  // Per-begin generation: the hidden send's late answer arrives while
  // the restored attempt's Retry is on the wire — it must settle nothing; only the Retry's does.
  // TWIN: Android CreateFormMemoryTest.aHiddenSendsLateAnswerNeverSettlesTheRetry /
  // iOS CreateSubmitStoreTests.testAHiddenSendsLateAnswerNeverSettlesTheRetry.
  it("a hidden send's late answer cannot settle the restored attempt's Retry", async () => {
    const answers: Array<(ack: WriteAck<{ id: string }>) => void> = [];
    const { result, rerender, onAcknowledged, send } = setup(vi.fn(() => new Promise<WriteAck<{ id: string }>>((resolve) => { answers.push(resolve); })));
    act(() => { void result.current.submit(body()); });
    const original = result.current.snapshot!;
    rerender({ scope: { ...owner(), subjectId: "m2" } });
    rerender({ scope: owner() });
    expect(result.current.phase).toBe("unknown");
    act(() => { void result.current.retry(); });
    expect(send).toHaveBeenCalledTimes(2);
    expect(send.mock.calls[1][0]).toBe(original);
    await act(async () => { answers[0]({ outcome: "confirmed", result: { id: "late" } }); });
    expect(onAcknowledged).not.toHaveBeenCalled();
    expect(result.current.phase).toBe("submitting");
    await act(async () => { answers[1]({ outcome: "confirmed", result: { id: "saved-1" } }); });
    expect(onAcknowledged).toHaveBeenCalledTimes(1);
    expect(result.current.result).toEqual({ id: "saved-1" });
  });

  it("sign-out and a family switch still erase a hidden attempt", async () => {
    for (const boundary of ["phi-cleared", "family"] as const) {
      const { result, rerender, unmount } = setup();
      await act(async () => { await result.current.submit(body()); });
      rerender({ scope: { ...owner(), subjectId: "m2" } });
      if (boundary === "phi-cleared") act(() => { window.dispatchEvent(new Event(LOCAL_PHI_CLEARED_EVENT)); });
      else rerender({ scope: { ...owner(), subjectId: "m2", familyId: "f2" } });
      rerender({ scope: owner() });
      expect(result.current.snapshot).toBeNull();
      expect(result.current.phase).toBe("editing");
      unmount();
    }
  });

  it("live session epoch fences dispatch and late errors without rerender", async () => {
    let reject!: (e: Error) => void;
    const { result, send, onAcknowledged } = setup(vi.fn(() => new Promise((_, fail) => { reject = fail; })));
    act(() => { void result.current.submit(body()); });
    session.epoch++;
    await act(async () => { reject(new Error("late")); });
    expect(result.current.snapshot).toBeNull();
    expect(result.current.error).toBeNull();
    expect(onAcknowledged).not.toHaveBeenCalled();
    await act(async () => { await result.current.submit(body()); await result.current.retry(); });
    expect(send).toHaveBeenCalledTimes(1);
  });

  it("stale handles cannot submit or clear the replacement owner's attempt", async () => {
    const { result, rerender, send } = setup();
    const stale = result.current;
    rerender({ scope: { ...owner(), familyId: "f2" } });
    await act(async () => { await stale.submit(body()); });
    expect(send).not.toHaveBeenCalled();
    await act(async () => { await result.current.submit(body()); });
    const replacement = result.current.snapshot;
    await act(async () => { await stale.retry(); stale.correct(body()); stale.startNewAfterReview(); stale.clear(); });
    expect(send).toHaveBeenCalledTimes(1);
    expect(result.current.snapshot).toBe(replacement);
  });

  it("unmount and clear invalidate pending acknowledgement", async () => {
    for (const teardown of ["unmount", "clear"] as const) {
      let finish!: (ack: WriteAck<{ id: string }>) => void;
      const { result, unmount, onAcknowledged } = setup(vi.fn(() => new Promise((resolve) => { finish = resolve; })));
      act(() => { void result.current.submit(body()); });
      act(() => { if (teardown === "clear") result.current.clear(); else unmount(); });
      await act(async () => { finish({ outcome: "confirmed", result: { id: "late" } }); });
      expect(onAcknowledged).not.toHaveBeenCalled();
      unmount();
    }
  });

  it("session teardown event destroys mounted details", async () => {
    const { result } = setup();
    await act(async () => { await result.current.submit(body()); });
    act(() => { window.dispatchEvent(new Event(LOCAL_PHI_CLEARED_EVENT)); });
    expect(result.current.snapshot).toBeNull();
    expect(result.current.error).toBeNull();
  });

  it.each([
    [HORIZON - 1, HORIZON - 1, true],
    [HORIZON, HORIZON - 1, false],
    [HORIZON - 1, HORIZON, false],
    [HORIZON + 1000, 0, false],
    [-1, 10, false],
    [10, -1, false],
    [NaN, 10, false],
    [10, Infinity, false],
  ])("expiry_boundary_and_clocks (wall %s, mono %s)", async (wall, mono, allowed) => {
    const { result, send, time } = setup();
    await act(async () => { await result.current.submit(body()); });
    const original = result.current.snapshot;
    time.wall += wall;
    time.mono += mono;
    await act(async () => { await result.current.retry(); });
    expect(send).toHaveBeenCalledTimes(allowed ? 2 : 1);
    expect(result.current.phase).toBe(allowed ? "unknown" : "parked");
    expect(result.current.canRetry).toBe(allowed);
    expect(result.current.snapshot).toBe(original);
    if (!allowed) expect(result.current.error).toBe("This attempt is too old to retry safely. Check your saved history before starting a new entry.");
  });

  it("wall rollback below the last observation parks even above capture", async () => {
    const { result, time, send } = setup();
    await act(async () => { await result.current.submit(body()); });
    time.wall += 1000;
    time.mono += 1000;
    await act(async () => { await result.current.retry(); });
    time.wall -= 1;
    time.mono += 1;
    await act(async () => { await result.current.retry(); });
    expect(send).toHaveBeenCalledTimes(2);
    expect(result.current.phase).toBe("parked");
  });

  it("a corrected refusal is sent under a new key once the clock makes its attempt unsafe", async () => {
    const { result, time, send } = setup(vi.fn().mockRejectedValueOnce(new ApiError(422, "invalid", undefined, true))
      .mockResolvedValue({ outcome: "confirmed", result: { id: "saved" } }));
    await act(async () => { await result.current.submit(body()); });
    time.wall -= 1000;
    act(() => result.current.correct({ ...body(), value: 73 }));
    await act(async () => { await result.current.submit({ ...body(), value: 73 }); });
    expect(result.current.phase).toBe("confirmed");
    expect(send).toHaveBeenCalledTimes(2);
    expect(send.mock.calls[1][0].body.value).toBe(73);
    expect(send.mock.calls[1][0].key).not.toBe(send.mock.calls[0][0].key);
  });

  it.each([
    ["2026-03-29T00:30:00Z", "2026-03-29T01:30:00Z"],
    ["2026-10-25T00:30:00Z", "2026-10-25T01:30:00Z"],
  ])("London DST display change preserves epoch age (%s → %s)", async (from, to) => {
    const { result, time, send } = setup();
    time.wall = Date.parse(from);
    await act(async () => { await result.current.submit(body()); });
    const frozen = result.current.snapshot;
    time.wall = Date.parse(to); time.mono += 3_600_000;
    await act(async () => { await result.current.retry(); });
    expect(send).toHaveBeenCalledTimes(2);
    expect(result.current.snapshot).toBe(frozen);
    expect(time.wall - frozen!.capturedAtMs).toBe(3_600_000);
  });

  it.each([NaN, Infinity, undefined])("untrustworthy capture never dispatches (%s)", async (capture) => {
    const { result, time, send } = setup();
    time.wall = capture as number;
    await act(async () => { await result.current.submit(body()); });
    expect(send).not.toHaveBeenCalled();
    expect(result.current.phase).toBe("parked");
  });

  it("a new attempt parked before dispatch cannot retain a previous confirmation", async () => {
    const { result, time, send } = setup(vi.fn().mockResolvedValue({ outcome: "confirmed", result: { id: "previous" } }));
    await act(async () => { await result.current.submit(body()); });
    expect(result.current.result).toEqual({ id: "previous" });
    time.wall = NaN;
    await act(async () => { await result.current.submit(body()); });
    expect(result.current.phase).toBe("parked");
    expect(send).toHaveBeenCalledTimes(1);
    expect(result.current.result).toBeNull();
  });

  it.each(["confirmed", "queued"] as const)("%s retires key only after acknowledgement", async (outcome) => {
    const { result, send, onAcknowledged } = setup(vi.fn().mockResolvedValue(outcome === "confirmed" ? { outcome, result: { id: "saved" } } : { outcome }));
    await act(async () => { await result.current.submit(body()); });
    expect(result.current.phase).toBe(outcome);
    expect(result.current.snapshot).toBeNull();
    expect(result.current.result).toEqual(outcome === "confirmed" ? { id: "saved" } : null);
    expect(onAcknowledged).toHaveBeenCalledTimes(1);
    const original = send.mock.calls[0][0];
    await act(async () => { await result.current.submit(body()); });
    expect(send.mock.calls[1][0].key).not.toBe(original.key);
  });
});

it("keeps a safe refusal explanation alongside the canonical recovery guidance", async () => {
  const send = vi.fn().mockRejectedValue(new ApiError(409, "person_reserved", undefined, true));
  const { result } = renderHook(() => useFormWrite({ owner: owner(), send,
    failureMessage: () => "Only the previous login can use this person." }));
  await act(async () => { await result.current.submit(body()); });
  expect(result.current.error).toContain("Only the previous login can use this person.");
  expect(result.current.error).toContain("Check your saved history");
  expect(result.current.canRetry).toBe(false);
});

// A multi-person launcher allocates every child before any child can reach the transport.
it("uses the child identity captured before dispatch, including its original age", async () => {
  const hook = setup();
  const captured = { owner: owner(), body: body(), key: "preallocated-child", capturedAtMs: NOW - 1000, capturedMonoMs: 0 };
  await act(async () => { await hook.result.current.submit(body(), captured); });
  expect(hook.send.mock.calls[0][0]).toEqual(captured);
  await act(async () => { await hook.result.current.retry(); });
  expect(hook.send.mock.calls[1][0]).toEqual(captured);
});
it("refuses a preallocated child from another owner", async () => {
  const hook = setup();
  const captured = { owner: { ...owner(), familyId: "other" }, body: body(), key: "preallocated-child", capturedAtMs: NOW, capturedMonoMs: 1000 };
  await act(async () => { await hook.result.current.submit(body(), captured); });
  expect(hook.send).not.toHaveBeenCalled();
});
it("parks a child whose initial capture expired before dispatch", async () => {
  const hook = setup();
  const captured = { owner: owner(), body: body(), key: "preallocated-child", capturedAtMs: NOW - HORIZON, capturedMonoMs: 0 };
  await act(async () => { await hook.result.current.submit(body(), captured); });
  expect(hook.send).not.toHaveBeenCalled();
  expect(hook.result.current.phase).toBe("parked");
});

// `retainAcrossUnmount` keeps an unresolved attempt in memory for the session, beyond the
// mount, per owner — the in-mount parking extended across unmount.
// TWIN: Android MainViewModel.supplyMemoryFor (CreateFormMemory) / iOS CreateSubmitStore.
describe("retainAcrossUnmount", () => {
  const stock = (item = "s1", patch: Partial<WriteOwner> = {}): WriteOwner => ({ ...owner(), endpoint: `supplements/${item}/stock`, ...patch });
  const lost = () => vi.fn().mockRejectedValue(new Error("response lost"));
  function mountForm(scope: WriteOwner, send = lost(), retain = true, strict = false) {
    const clock = { wallMs: () => NOW, monotonicMs: () => 1000 };
    const onAcknowledged = vi.fn();
    const hook = renderHook(({ s }) => useFormWrite<ReturnType<typeof body>, { id: string }>({
      owner: s, send, clock, onAcknowledged, ...(retain ? { retainAcrossUnmount: true } : {}),
    }), { initialProps: { s: scope }, reactStrictMode: strict });
    return { ...hook, send, onAcknowledged };
  }
  async function loseAndLeave(scope = stock(), retain = true) {
    const form = mountForm(scope, lost(), retain);
    await act(async () => { await form.result.current.submit(body()); });
    expect(form.result.current.phase).toBe("unknown");
    const snapshot = form.result.current.snapshot!;
    form.unmount();
    return snapshot;
  }
  // Unmount first (a still-mounted form parks its attempt), then end the session.
  afterEach(() => { cleanup(); window.dispatchEvent(new Event(LOCAL_PHI_CLEARED_EVENT)); });

  it("an unresolved attempt survives unmount; Retry on the new mount replays the same key", async () => {
    const original = await loseAndLeave();
    const send = vi.fn().mockResolvedValue({ outcome: "confirmed", result: { id: "saved" } });
    const back = mountForm(stock(), send);
    expect(back.result.current.snapshot).toBe(original);
    expect(back.result.current.phase).toBe("unknown");
    expect(back.result.current.error).toBe("We couldn't confirm whether this was saved. Your details are still here.");
    expect(back.result.current.editsLocked).toBe(true);
    expect(back.result.current.canRetry).toBe(true);
    await act(async () => { await back.result.current.retry(); });
    expect(send.mock.calls[0][0]).toBe(original);
    expect(back.result.current.phase).toBe("confirmed");
    expect(back.onAcknowledged).toHaveBeenCalledTimes(1);
    // A confirmed attempt is never retained.
    back.unmount();
    expect(mountForm(stock()).result.current.snapshot).toBeNull();
  });

  it("restores under StrictMode's replayed mount effects", async () => {
    const original = await loseAndLeave();
    const back = mountForm(stock(), lost(), true, true);
    expect(back.result.current.snapshot).toBe(original);
    expect(back.result.current.phase).toBe("unknown");
    expect(back.result.current.canRetry).toBe(true);
  });

  it("an attempt still on the wire at unmount returns as unknown; its late answer settles nothing", async () => {
    let finish!: (ack: WriteAck<{ id: string }>) => void;
    const first = mountForm(stock(), vi.fn(() => new Promise<WriteAck<{ id: string }>>((resolve) => { finish = resolve; })));
    act(() => { void first.result.current.submit(body()); });
    const original = first.result.current.snapshot!;
    first.unmount();
    await act(async () => { finish({ outcome: "confirmed", result: { id: "late" } }); });
    expect(first.onAcknowledged).not.toHaveBeenCalled();
    const send = vi.fn().mockResolvedValue({ outcome: "confirmed", result: { id: "saved" } });
    const back = mountForm(stock(), send);
    expect(back.result.current.snapshot).toBe(original);
    expect(back.result.current.phase).toBe("unknown");
    expect(back.result.current.canRetry).toBe(true);
    await act(async () => { await back.result.current.retry(); });
    expect(send.mock.calls[0][0].key).toBe(original.key);
  });

  it("is held per owner: another item starts afresh, and visiting it keeps the first", async () => {
    const original = await loseAndLeave(stock("s1"));
    const other = mountForm(stock("s2"));
    expect(other.result.current.snapshot).toBeNull();
    expect(other.result.current.phase).toBe("editing");
    other.unmount();
    expect(mountForm(stock("s1")).result.current.snapshot).toBe(original);
  });

  it.each(["phi-cleared", "epoch", "user", "family"] as const)("the session boundary (%s) drops it", async (boundary) => {
    await loseAndLeave();
    if (boundary === "phi-cleared") window.dispatchEvent(new Event(LOCAL_PHI_CLEARED_EVENT));
    else if (boundary === "epoch") session.epoch++;
    else mountForm(stock("s1", boundary === "user" ? { userId: "u2" } : { familyId: "f2" })).unmount();
    if (boundary === "epoch") {
      expect(mountForm(stock()).result.current.snapshot).toBeNull();
      // Nor does the old session's attempt come back if the epoch were reused.
      session.epoch--;
    }
    const back = mountForm(stock());
    expect(back.result.current.snapshot).toBeNull();
    expect(back.result.current.phase).toBe("editing");
  });

  it("UnitProvider re-adopting the same user and family keeps it", async () => {
    adoptRetainedWriteScope("u1", "f1");
    const original = await loseAndLeave();
    adoptRetainedWriteScope("u1", "f1");
    expect(mountForm(stock()).result.current.snapshot).toBe(original);
  });

  it.each([["family", "u1", "f2"], ["user", "u2", "f1"]] as const)(
    "a %s switch erases it even with no form mounted to notice (UnitProvider adopts)", async (_switch, user, family) => {
      adoptRetainedWriteScope("u1", "f1");
      await loseAndLeave();
      adoptRetainedWriteScope(user, family);
      adoptRetainedWriteScope("u1", "f1"); // ...and back: still gone.
      expect(mountForm(stock()).result.current.snapshot).toBeNull();
    });

  it("default-off callers keep nothing past unmount, and leave nothing for opted-in ones", async () => {
    await loseAndLeave(stock(), false);
    expect(mountForm(stock(), lost(), false).result.current.snapshot).toBeNull();
    expect(mountForm(stock(), lost(), true).result.current.snapshot).toBeNull();
  });
});
