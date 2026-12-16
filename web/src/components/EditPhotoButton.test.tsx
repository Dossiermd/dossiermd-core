// Regression cover for the photo dialog that could not be left while an upload was in flight.
//
// EditPhotoButton ignored every close request (Escape, the X, the backdrop) while the upload was
// pending, and the crop dialog's own Cancel is disabled while saving. A photo is a multipart
// upload, so request() gives it the 5-minute budget: on a stalled network the user was held in
// front of a dialog they could not leave for five minutes (and, before the query client stopped
// pausing mutations, indefinitely). Closing is safe: the camera trigger stays disabled until the
// upload settles, so no second upload can start, and the upload's toast still reports how it ended.
// The trigger is busy (aria-disabled + a spinner), not `disabled`, so the focus handed back to it
// on close lands there instead of on <body>.
//
// The story harness (vitest.setup.ts) globally vi.mock()s "@/lib/api" and answers every upload at
// once. Undo that so the real request() runs against a fetch that has not answered yet.
import { vi } from "vitest";
vi.unmock("@/lib/api");
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
// react-easy-crop reports the crop area only after measuring the rendered image, which jsdom never
// lays out, so Save would stay disabled. Report a fixed area on mount instead.
vi.mock("react-easy-crop", async () => {
  const { useEffect } = await import("react");
  const area = { x: 0, y: 0, width: 100, height: 100 };
  return {
    default: ({ onCropComplete }: { onCropComplete: (a: typeof area, px: typeof area) => void }) => {
      useEffect(() => onCropComplete(area, area), [onCropComplete]);
      return null;
    },
  };
});

import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { toast } from "sonner";
import { EditPhotoButton } from "@/components/EditPhotoButton";
import { createQueryClient } from "@/lib/queryClient";
import { resetOfflineState } from "@/lib/offlineState";
import type { Member } from "@/lib/types";

const member = { id: "person-1", display_name: "Alex", has_photo: false } as Member;

function jsonResp(status: number, body: unknown) {
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText: "STATUS_TEXT",
    headers: new Headers({ "content-type": "application/json" }),
    json: async () => body,
  } as unknown as Response;
}

const realCreateObjectURL = URL.createObjectURL;
const realRevokeObjectURL = URL.revokeObjectURL;

/** The upload's fetch, which answers only when the test says so: a stalled network. */
let answerUpload: (res: Response) => void;
/** …or fails the way fetch does when the host cannot be reached. */
let failUpload: (err: unknown) => void;
let fetchMock: ReturnType<typeof vi.fn>;

beforeEach(() => {
  resetOfflineState();
  fetchMock = vi.fn(
    () =>
      new Promise<Response>((done, fail) => {
        answerUpload = done;
        failUpload = fail;
      }),
  );
  vi.stubGlobal("fetch", fetchMock);
  URL.createObjectURL = vi.fn(() => "blob:picked-photo");
  URL.revokeObjectURL = vi.fn();
  // jsdom has no canvas and never loads images; cropToBlob needs both to produce the JPEG.
  const ctx = { fillStyle: "", fillRect: vi.fn(), drawImage: vi.fn() };
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockImplementation(
    (() => ctx) as unknown as HTMLCanvasElement["getContext"],
  );
  vi.spyOn(HTMLCanvasElement.prototype, "toBlob").mockImplementation((done) =>
    done(new Blob(["jpeg"], { type: "image/jpeg" })),
  );
  vi.stubGlobal(
    "Image",
    class extends EventTarget {
      set src(_value: string) {
        queueMicrotask(() => this.dispatchEvent(new Event("load")));
      }
    },
  );
  vi.mocked(toast.success).mockClear();
  vi.mocked(toast.error).mockClear();
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  URL.createObjectURL = realCreateObjectURL;
  URL.revokeObjectURL = realRevokeObjectURL;
  resetOfflineState();
});

/** The OS file picker the camera trigger opens, and the calls made to it. */
let openPicker: ReturnType<typeof vi.spyOn>;

/** Pick a photo, press Save, and leave the upload pending on the network. */
async function startAStalledUpload() {
  render(
    <QueryClientProvider client={createQueryClient()}>
      <EditPhotoButton familyId="fam-1" member={member} />
    </QueryClientProvider>,
  );
  const user = userEvent.setup();
  // As a person does it: press the camera trigger (it keeps the focus while the OS picker is up),
  // then the picker hands back a file. user.upload() would focus the file input instead, which a
  // real page never can (it is display:none), and Radix returns focus to what was focused.
  const input = screen.getByLabelText("Upload profile photo") as HTMLInputElement;
  openPicker = vi.spyOn(input, "click").mockImplementation(() => {});
  await user.click(screen.getByRole("button", { name: "Add photo" }));
  expect(openPicker).toHaveBeenCalledTimes(1);
  fireEvent.change(input, {
    target: { files: [new File([new Uint8Array([137,80,78,71,13,10,26,10])], "me.png", { type: "image/png" })] },
  });
  const dialog = await screen.findByRole("dialog", { name: "Position photo" });
  const save = within(dialog).getByRole("button", { name: /Save photo/ });
  await waitFor(() => expect((save as HTMLButtonElement).disabled).toBe(false));
  await user.click(save);
  await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
  // The upload is in flight: the dialog shows it is saving.
  await waitFor(() => expect((save as HTMLButtonElement).disabled).toBe(true));
  return user;
}

describe("EditPhotoButton on a stalled network", () => {
  it("aPendingUploadDoesNotTrapTheUserInTheDialog", async () => {
    const user = await startAStalledUpload();

    await user.keyboard("{Escape}");

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    // Closing cannot start a second upload: the trigger stays busy until this one settles.
    const trigger = screen.getByRole("button", { name: /Uploading/ });
    expect(trigger.getAttribute("aria-disabled")).toBe("true");
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("aClosedCropDialogLeavesABusyFocusedTrigger", async () => {
    const user = await startAStalledUpload();

    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    // Only dimmed, the trigger said nothing about the upload still running, and focus dropped to
    // <body>: the dialog has no Radix trigger to return it to, and a `disabled` one can't take it.
    const trigger = screen.getByRole("button", { name: /Uploading/ });
    expect(trigger.getAttribute("aria-busy")).toBe("true");
    await waitFor(() => expect(document.activeElement).toBe(trigger));
    // Busy, not live: a press cannot start a second upload.
    await user.click(trigger);
    expect(openPicker).toHaveBeenCalledTimes(1);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("anUnreachableUploadSaysSo", async () => {
    await startAStalledUpload();

    // The upload never reached DossierMD. "Upload failed." hid that it was the connection.
    failUpload(new TypeError("Failed to fetch"));

    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith("Can't reach DossierMD. You may be offline."),
    );
  });

  it("anUploadThatFinishesAfterTheDialogClosedStillReportsItsOutcome", async () => {
    const user = await startAStalledUpload();
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    answerUpload(jsonResp(200, { ...member, has_photo: true }));

    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Photo updated"));
    const trigger = await screen.findByRole("button", { name: "Add photo" });
    expect(trigger.getAttribute("aria-busy")).not.toBe("true");
    expect(trigger.getAttribute("aria-disabled")).not.toBe("true");
    expect(toast.error).not.toHaveBeenCalled();
  });
});

it("refuses active bytes before the crop renderer", async () => {
  render(<QueryClientProvider client={createQueryClient()}><EditPhotoButton familyId="fam" member={member} /></QueryClientProvider>);
  fireEvent.change(screen.getByLabelText("Upload profile photo"), {target: {files: [new File(["<svg onload='alert(1)'></svg>"], "me.png", {type: "image/png"})]}});
  await waitFor(() => expect(toast.error).toHaveBeenCalled());
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(fetchMock).not.toHaveBeenCalled();
});
