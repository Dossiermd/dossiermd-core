import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { FormWriteError } from "@/components/FormWriteError";
import { useFormWrite, type WriteAck } from "@/lib/useFormWrite";

vi.mock("@/lib/api", () => ({
  sessionEpoch: () => 1,
  LOCAL_PHI_CLEARED_EVENT: "dm-local-phi-cleared",
  // useFormWrite checks `instanceof ApiError`; a mock without the export rejects inside submit.
  ApiError: class extends Error {
    constructor(public status: number, message: string, public detail?: unknown) { super(message); }
  },
}));
afterEach(cleanup);

it("uses the public recovery hint with the sole alert and Retry", () => {
  const recoveryHint = "Your answers stay here while this page is open. If you leave, ask the sender to check pending submissions.";
  const write = { phase: "unknown" as const, error: "We couldn't confirm whether this was saved. Your details are still here.", busy: false, canRetry: true, editsLocked: true, failureRevision: 1 };
  const { rerender } = render(<FormWriteError id="public-error" write={write} onRetry={vi.fn()} recoveryHint={recoveryHint} />);
  expect(screen.getByText(recoveryHint)).toBeDefined();
  expect(screen.queryByText(/saved history/)).toBeNull();
  expect(screen.queryByRole("link")).toBeNull();
  const alert = screen.getByRole("alert");
  expect(screen.getAllByRole("button", { name: "Retry" })).toHaveLength(1);
  rerender(<FormWriteError id="public-error" write={write} onRetry={vi.fn()} recoveryHint={recoveryHint} />);
  expect(screen.getByRole("alert")).toBe(alert);
});

it("associates one persistent alert with the form and supports keyboard Retry while disabling pending retries", async () => {
  const user = userEvent.setup();
  let finish!: (ack: WriteAck<{ id: string }>) => void;
  const send = vi.fn().mockRejectedValueOnce(new Error("response lost"))
    .mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }));
  function Form() {
    const write = useFormWrite({ owner: { epoch: 1, userId: "u", familyId: "f", subjectId: "m", endpoint: "measurements" }, send });
    return <form aria-label="Reading" aria-describedby="write-error" onSubmit={(e) => { e.preventDefault(); void write.submit({ value: 72.5 }); }}>
      <button type="submit" disabled={write.busy}>Save</button>
      <FormWriteError id="write-error" write={write} onRetry={write.retry} />
    </form>;
  }
  const { rerender } = render(<Form />);
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  const firstAlert = await screen.findByRole("alert");
  expect(firstAlert.textContent).toContain("We couldn't confirm whether this was saved. Your details are still here.");
  expect(screen.getByRole("form").getAttribute("aria-describedby")?.split(" ")).toContain("write-error");
  const retry = screen.getByRole("button", { name: "Retry" }) as HTMLButtonElement;
  expect(retry.type).toBe("button");
  retry.focus();
  expect(document.activeElement).toBe(retry);
  rerender(<Form />);
  expect(screen.getByRole("alert")).toBe(firstAlert);
  await user.keyboard("{Enter}");
  expect((screen.getByRole("button", { name: "Retry" }) as HTMLButtonElement).disabled).toBe(true);
  expect(screen.getByRole("alert")).toBe(firstAlert);
  await user.keyboard("{Enter}");
  expect(send).toHaveBeenCalledTimes(2);
  await act(async () => { finish({ outcome: "confirmed", result: { id: "saved" } }); });
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.getByRole("status").textContent).toBe("Saved");
});

it("keeps field-error associations and announces each failure transition once", async () => {
  const send = vi.fn().mockRejectedValue({ status: 422, isApiResponse: true, detail: [{ loc: ["body", "value"], msg: "Check value" }] });
  function Form() {
    const write = useFormWrite({ owner: { epoch: 1, userId: "u", familyId: "f", subjectId: "m", endpoint: "measurements" }, send });
    return <form aria-describedby="write-error">
      <label>Value<input aria-invalid={!!write.fieldErrors} aria-describedby={write.fieldErrors ? "value-error write-error" : undefined} /></label>
      {write.fieldErrors != null && <span id="value-error">Check value</span>}
      <button type="button" onClick={() => void write.submit({ value: 72.5 })}>Save</button>
      <FormWriteError id="write-error" write={write} onRetry={write.retry} />
    </form>;
  }
  const { rerender } = render(<Form />);
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  const first = await screen.findByRole("alert");
  expect(first.textContent).toContain("Check the highlighted details and try again.");
  expect(screen.getByLabelText("Value").getAttribute("aria-describedby")).toBe("value-error write-error");
  rerender(<Form />);
  expect(screen.getByRole("alert")).toBe(first);
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Save" })); });
  expect(send).toHaveBeenCalledTimes(2);
  expect(screen.getAllByRole("alert")).toHaveLength(1);
  expect(screen.getByRole("alert")).not.toBe(first);
});

it("never offers to resend the old body once a refusal unlocked the fields", async () => {
  const send = vi.fn().mockRejectedValueOnce({ status: 422, isApiResponse: true }).mockResolvedValue({ outcome: "confirmed", result: null });
  function Form() {
    const [value, setValue] = useState("first");
    const write = useFormWrite({ owner: { epoch: 1, userId: "u", familyId: "f", subjectId: "m", endpoint: "measurements" }, send });
    return <><input aria-label="Value" value={value} onChange={(e) => setValue(e.target.value)} />
      <button type="button" onClick={() => void write.submit({ value })}>Save</button>
      <FormWriteError id="write-error" write={write} onRetry={write.retry} /></>;
  }
  render(<Form />);
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await screen.findByRole("alert");
  expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
  fireEvent.change(screen.getByLabelText("Value"), { target: { value: "corrected" } });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Save" })); });
  expect(send.mock.calls[1][0].body).toEqual({ value: "corrected" });
  expect(send.mock.calls[1][0].key).toBe(send.mock.calls[0][0].key);
});

it("keeps Retry for a refused write that has nothing to correct", () => {
  const onRetry = vi.fn();
  const write = { phase: "failed" as const, error: "Too many requests.", busy: false, canRetry: true, editsLocked: false, failureRevision: 1 };
  const { rerender } = render(<FormWriteError id="write-error" write={write} onRetry={onRetry} />);
  expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
  rerender(<FormWriteError id="write-error" nothingToCorrect write={write} onRetry={onRetry} />);
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  expect(onRetry).toHaveBeenCalledTimes(1);
});

it("shows queued status and suppresses Retry for parked attempts", () => {
  const onRetry = vi.fn();
  const write = { phase: "parked" as const, error: "Check your saved history.", busy: false, canRetry: false, editsLocked: true, failureRevision: 1 };
  const { rerender } = render(<FormWriteError id="write-error" write={write} onRetry={onRetry} />);
  expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
  rerender(<FormWriteError id="write-error" write={{ ...write, phase: "queued", error: null }} onRetry={onRetry} />);
  expect(screen.getByRole("status").textContent).toBe("Saved on this device — waiting to sync.");
});


it.each([404, 409])("confirms history review before resetting a spent %s attempt without sending", async (status) => {
  const send = vi.fn().mockRejectedValue({ status, isApiResponse: true });
  function Form() {
    const write = useFormWrite({ owner: { epoch: 1, userId: "u", familyId: "f", subjectId: "m", endpoint: "events" }, send });
    return <><button disabled={write.editsLocked} onClick={() => void write.submit({ title: "Appointment" })}>Save</button>
      <FormWriteError id="write-error" write={write} onRetry={write.retry} onStartNewAfterReview={write.startNewAfterReview} /></>;
  }
  render(<Form />);
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await screen.findByRole("alert");
  fireEvent.click(screen.getByRole("button", { name: "Start a new entry" }));
  expect((screen.getByRole("button", { name: "Save", hidden: true }) as HTMLButtonElement).disabled).toBe(true);
  expect(screen.getByText("Check your saved history first. This entry may already have been saved. Starting again could create a duplicate.")).toBeDefined();
  fireEvent.click(screen.getByRole("button", { name: "Keep this entry" }));
  expect((screen.getByRole("button", { name: "Save" }) as HTMLButtonElement).disabled).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: "Start a new entry" }));
  fireEvent.click(screen.getByRole("button", { name: "Start new entry" }));
  expect(screen.queryByRole("alert")).toBeNull();
  expect((screen.getByRole("button", { name: "Save" }) as HTMLButtonElement).disabled).toBe(false);
  expect(send).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await screen.findByRole("alert");
  expect(send.mock.calls[1][0].key).not.toBe(send.mock.calls[0][0].key);
});

it("does not offer a fresh attempt for an unknown outcome", () => {
  render(<FormWriteError id="write-error" write={{ phase: "unknown", error: "Unknown", busy: false, canRetry: true, editsLocked: true, failureRevision: 1 }}
    onRetry={vi.fn()} onStartNewAfterReview={vi.fn()} />);
  expect(screen.queryByRole("button", { name: "Start a new entry" })).toBeNull();
});


it("closes review confirmation when the attempt or owner is cleared", () => {
  const write = { phase: "parked" as const, error: "Check your saved history.", busy: false, canRetry: false, editsLocked: true, failureRevision: 1 };
  const restart = vi.fn();
  const view = render(<FormWriteError id="review-error" write={write} onRetry={vi.fn()} onStartNewAfterReview={restart} />);
  fireEvent.click(screen.getByRole("button", { name: "Start a new entry" }));
  expect(screen.getByRole("dialog", { name: "Start a new entry?" })).toBeDefined();
  view.rerender(<FormWriteError id="review-error" write={{ ...write, phase: "editing", error: null }} onRetry={vi.fn()} onStartNewAfterReview={restart} />);
  view.rerender(<FormWriteError id="review-error" write={{ ...write, failureRevision: 2 }} onRetry={vi.fn()} onStartNewAfterReview={restart} />);
  expect(screen.queryByRole("dialog", { name: "Start a new entry?" })).toBeNull();
  expect(restart).not.toHaveBeenCalled();
});
