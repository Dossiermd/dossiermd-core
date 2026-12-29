// The dialog around the confirm card: D4 (no voice offline — say so, don't record), the parse
// request carrying the time zone, and "Start over" keeping what was typed. The card itself is
// covered by VoiceReviewCard.stories.tsx (play + axe) and lib/voiceDraft.test.ts.
//
// The harness mocks api MUTATIONS (.storybook/vitest.setup.ts); the parse is a plain request, so
// it goes through the fetch spy below.
import { measurementRefusalMessage } from "@/lib/measurementBounds";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState } from "react";
import { toast } from "sonner";
import { api, ApiError, NetworkError } from "@/lib/api";
import { localSpeechAvailable, localSpeechReady, localSpeechSupported, releaseLocalSpeech } from "@/lib/speech";

import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fetchUrl } from "@/test/fetchUrl";
import { demoMe, demoMembers, demoUnit } from "../../.storybook/withApp";
import type { VoiceIntentOut } from "@/lib/voice";
import { ActiveMemberProvider } from "@/providers/ActiveMemberProvider";
import { AuthContext } from "@/providers/AuthProvider";
import { UnitContext } from "@/providers/UnitProvider";
import { watchOneRefetch } from "@/test/ownEcho";
import { VOICE_OFFLINE_COPY, VoiceAssistantDialog } from "./VoiceAssistantDialog";

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn() } }));
vi.mock("@/lib/speech", async (original) => ({
  ...(await original<typeof import("@/lib/speech")>()),
  releaseLocalSpeech: vi.fn(),
  localSpeechAvailable: vi.fn(),
  localSpeechReady: vi.fn(),
  localSpeechSupported: vi.fn(),
}));
vi.mock("@/lib/api", async (original) => {
  const actual = await original<typeof import("@/lib/api")>();
  return { ...actual, api: { ...actual.api, applyVoiceBatch: vi.fn(), voiceAvailable: vi.fn(), transcribeAudio: vi.fn() } };
});

function DialogHarness() {
  const [open, setOpen] = useState(true);
  return <>
    <button type="button" onClick={() => setOpen(true)}>Open voice</button>
    <VoiceAssistantDialog open={open} onOpenChange={setOpen} />
  </>;
}

function json(body: unknown) {
  return { ok: true, status: 200, statusText: "OK", json: async () => body } as unknown as Response;
}

const INTENT: VoiceIntentOut = {
  kind: "water",
  confidence: 0.9,
  summary: "",
  member_id: "mem_self",
  member_name: "Jane Doe",
  candidates: [],
  journal_tags: [],
  food_items: [],
  metric_type: "other",
  custom_metric: "hydration",
  value: 500,
  unit: "ml",
  transcript: "two glasses of water",
  tier: "grammar",
  actions: [
    {
      kind: "water",
      confidence: 0.9,
      summary: "",
      member_id: "mem_self",
      member_name: "Jane Doe",
      candidates: [],
      journal_tags: [],
      food_items: [],
      metric_type: "other",
      custom_metric: "hydration",
      value: 500,
      unit: "ml",
    },
  ],
};

/** Serves the parse (and empty lists for the side reads); records the parse bodies. */
function serve(parse: () => Promise<Response>) {
  const parsed: Record<string, unknown>[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const url = fetchUrl(input);
    if (url.pathname.endsWith("/voice-intent")) {
      parsed.push(JSON.parse(String(init?.body)));
      return parse();
    }
    return json(url.pathname.endsWith("/members") ? demoMembers : []);
  });
  return parsed;
}

function mount() {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity, gcTime: Infinity } },
  });
  qc.setQueryData(["members", "fam_demo"], demoMembers);
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <AuthContext.Provider
          value={{
            user: demoMe,
            loading: false,
            sessionUnverified: false,
            login: async () => null,
            completeTwofa: async () => {},
            loginWithPasskey: async () => {},
            logout: () => {},
            refreshUser: async () => {},
          }}
        >
          <UnitContext.Provider value={{ units: [demoUnit], activeUnit: demoUnit, setActiveUnitId: () => {} }}>
            <ActiveMemberProvider>
              <DialogHarness />
            </ActiveMemberProvider>
          </UnitContext.Provider>
        </AuthContext.Provider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return qc;
}

function setOnline(online: boolean) {
  Object.defineProperty(window.navigator, "onLine", { configurable: true, get: () => online });
}

const APPLIED = {
  results: [{ kind: "water", resource: "measurements", summary: "Logged", created_id: "r1", created_ids: ["r1"] }],
  idempotent_replay: false,
} as Awaited<ReturnType<typeof api.applyVoiceBatch>>;
const confirmButton = () => screen.getByRole("button", { name: /Confirm & save/ });
const keyOf = (call: number) => vi.mocked(api.applyVoiceBatch).mock.calls[call]?.[2];
async function reviewTyped() {
  fireEvent.click(await screen.findByRole("button", { name: /type instead/i }));
  fireEvent.change(screen.getByLabelText("Type your entry"), { target: { value: "two glasses of water" } });
  fireEvent.click(screen.getByRole("button", { name: "Continue" }));
  await screen.findByRole("button", { name: /Confirm & save/ });
}

describe("VoiceAssistantDialog", () => {
  beforeEach(() => {
    vi.mocked(api.voiceAvailable).mockReset().mockResolvedValue(true);
    vi.mocked(localSpeechSupported).mockReturnValue(false);
    vi.mocked(localSpeechReady).mockReturnValue(false);
    vi.mocked(localSpeechAvailable).mockResolvedValue(false);
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    vi.clearAllMocks();
    vi.mocked(api.applyVoiceBatch).mockReset();
    setOnline(true);
    localStorage.clear();
    vi.unstubAllGlobals();
    delete (navigator as { mediaDevices?: unknown }).mediaDevices;
  });

  it("offers typing before microphone access when neither tier is available", async () => {
    vi.mocked(api.voiceAvailable).mockResolvedValue(false);
    serve(async () => json(INTENT));
    mount();
    expect(await screen.findByText("Voice entry isn't available right now — you can type it instead.")).toBeTruthy();
    expect(screen.getByLabelText("Type your entry")).toBeTruthy();
    // A hosted user must never read deployment language (the 2026-10 prod report said
    // "isn't set up on this server").
    expect(document.body.textContent).not.toMatch(/this server|set up on|configured/i);
    expect(screen.queryByRole("button", { name: "Start recording" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Use mic" })).toBeNull();
    expect(api.transcribeAudio).not.toHaveBeenCalled();
  });

  it("waits for availability before offering recording", async () => {
    vi.mocked(api.voiceAvailable).mockReturnValue(new Promise(() => {}));
    serve(async () => json(INTENT));
    mount();
    expect(await screen.findByText("Checking voice entry…")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Start recording" })).toBeNull();
    expect(screen.getByRole("button", { name: /type instead/i })).toBeTruthy();
  });

  it.each(["focused", "draft"])("keeps the %s typing fallback through a status refetch", async (entry) => {
    let resolveStatus!: (available: boolean) => void;
    vi.mocked(api.voiceAvailable).mockResolvedValueOnce(false).mockImplementationOnce(() =>
      new Promise<boolean>((resolve) => { resolveStatus = resolve; }),
    );
    serve(async () => json(INTENT));
    const qc = mount();
    const field = await screen.findByLabelText("Type your entry") as HTMLTextAreaElement;
    if (entry === "draft") {
      fireEvent.change(field, { target: { value: "two glasses of water" } });
    } else {
      act(() => field.focus());
    }
    const draft = field.value;
    const focus = document.activeElement;
    let refresh!: Promise<void>;
    act(() => { refresh = qc.invalidateQueries({ queryKey: ["voice-status"] }); });
    await waitFor(() => expect(api.voiceAvailable).toHaveBeenCalledTimes(2));
    expect(screen.getByLabelText("Type your entry")).toBe(field);
    expect(field.value).toBe(draft);
    expect(document.activeElement).toBe(focus);
    await act(async () => {
      resolveStatus(true);
      await refresh;
    });
    expect(await screen.findByRole("button", { name: "Use mic" })).toBeTruthy();
    expect(screen.getByLabelText("Type your entry")).toBe(field);
    expect(field.value).toBe(draft);
    expect(document.activeElement).toBe(focus);
    fireEvent.click(screen.getByRole("button", { name: "Use mic" }));
    expect(await screen.findByRole("button", { name: "Start recording" })).toBeTruthy();
  });

  it("keeps the on-device tier when the sidecar is unavailable", async () => {
    vi.mocked(api.voiceAvailable).mockResolvedValue(false);
    vi.mocked(localSpeechSupported).mockReturnValue(true);
    vi.mocked(localSpeechReady).mockReturnValue(true);
    vi.mocked(localSpeechAvailable).mockResolvedValue(true);
    localStorage.setItem("dm.voice.localModelConsent", "yes");
    serve(async () => json(INTENT));
    mount();
    expect(await screen.findByRole("button", { name: "Start recording" })).toBeTruthy();
    expect(screen.queryByText("Voice entry isn't available right now — you can type it instead.")).toBeNull();
  });

  it("checks again on reopening after transcription becomes available", async () => {
    vi.mocked(api.voiceAvailable).mockResolvedValueOnce(false).mockResolvedValueOnce(true);
    serve(async () => json(INTENT));
    mount();
    await screen.findByText("Voice entry isn't available right now — you can type it instead.");
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    fireEvent.click(screen.getByRole("button", { name: "Open voice" }));
    expect(await screen.findByRole("button", { name: "Start recording" })).toBeTruthy();
    expect(api.voiceAvailable).toHaveBeenCalledTimes(2);
  });

  it("offers the local download before recording and typing after it is declined", async () => {
    vi.mocked(api.voiceAvailable).mockResolvedValue(false);
    vi.mocked(localSpeechSupported).mockReturnValue(true);
    vi.mocked(localSpeechAvailable).mockResolvedValue(true);
    serve(async () => json(INTENT));
    mount();
    expect(await screen.findByText("Transcribe on this device?")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Start recording" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Not now" }));
    expect(await screen.findByLabelText("Type your entry")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Start recording" })).toBeNull();
  });

  it.each([404, 503])("a transcription %s switches to plain typing copy for the selected family", async (status) => {
    vi.mocked(api.transcribeAudio).mockRejectedValue(new ApiError(status, "unavailable"));
    const stopTrack = vi.fn();
    Object.defineProperty(navigator, "mediaDevices", { configurable: true, value: {
      getUserMedia: async () => ({ getTracks: () => [{ stop: stopTrack }] }),
    } });
    class Recorder {
      state = "inactive";
      mimeType = "audio/webm";
      ondataavailable: ((event: { data: Blob }) => void) | null = null;
      onstop: (() => void) | null = null;
      start() { this.state = "recording"; }
      stop() {
        this.state = "inactive";
        this.ondataavailable?.({ data: new Blob(["audio"]) });
        this.onstop?.();
      }
    }
    vi.stubGlobal("MediaRecorder", Recorder);
    serve(async () => json(INTENT));
    mount();
    fireEvent.click(await screen.findByRole("button", { name: "Start recording" }));
    fireEvent.click(await screen.findByRole("button", { name: "Stop" }));
    expect(await screen.findByText("Voice entry isn't available right now — you can type it instead.")).toBeTruthy();
    expect(screen.getByLabelText("Type your entry")).toBeTruthy();
    expect(stopTrack).toHaveBeenCalled();
    expect(api.transcribeAudio).toHaveBeenCalledWith("fam_demo", expect.any(Blob), expect.any(String));
  });

  it("offline: says voice needs a connection and offers no recording", async () => {
    setOnline(false);
    serve(async () => json(INTENT));
    mount();
    expect(await screen.findByText(VOICE_OFFLINE_COPY)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Start recording" })).toBeNull();
    expect(screen.queryByRole("button", { name: /type instead/i })).toBeNull();
  });

  it("parses typed text with the time zone, shows the card, and Start over keeps the text", async () => {
    setOnline(true);
    const parsed = serve(async () => json(INTENT));
    mount();
    fireEvent.click(await screen.findByRole("button", { name: /type instead/i }));
    fireEvent.change(screen.getByLabelText("Type your entry"), { target: { value: "two glasses of water" } });
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));

    expect(await screen.findByLabelText("Log 500 ml of water for Jane Doe")).toBeTruthy();
    expect(parsed).toHaveLength(1);
    expect(parsed[0]).toMatchObject({ text: "two glasses of water", member_id: "mem_self" });
    expect(typeof parsed[0].tz).toBe("string");
    // The transcript is editable on the card.
    expect((screen.getByLabelText("What I heard") as HTMLTextAreaElement).value).toBe("two glasses of water");

    fireEvent.click(screen.getByRole("button", { name: "Start over" }));
    await waitFor(() =>
      expect((screen.getByLabelText("Type your entry") as HTMLTextAreaElement).value).toBe(
        "two glasses of water",
      ),
    );
  });

  it("a parse that can't reach the server shows the offline notice", async () => {
    setOnline(true);
    serve(async () => {
      throw new TypeError("Failed to fetch");
    });
    mount();
    fireEvent.click(await screen.findByRole("button", { name: /type instead/i }));
    fireEvent.change(screen.getByLabelText("Type your entry"), { target: { value: "mood 4" } });
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    expect(await screen.findByText(VOICE_OFFLINE_COPY)).toBeTruthy();
  });
  it("a retried batch locks the fields and keeps its body and key", async () => {
    serve(async () => json(INTENT));
    vi.mocked(api.applyVoiceBatch).mockRejectedValueOnce(new NetworkError()).mockResolvedValueOnce(APPLIED);
    mount();
    await reviewTyped();
    fireEvent.click(confirmButton());
    await screen.findByRole("alert");
    expect((screen.getByLabelText("Amount (ml)") as HTMLInputElement).closest("fieldset")?.disabled).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(api.applyVoiceBatch).toHaveBeenCalledTimes(2));
    expect(keyOf(0)).toMatch(/^[0-9a-f-]{32,36}$/);
    expect(keyOf(1)).toBe(keyOf(0));
    expect(vi.mocked(api.applyVoiceBatch).mock.calls[1]).toEqual(vi.mocked(api.applyVoiceBatch).mock.calls[0]);
  });

  it("a journal day that changed is read again by the next confirm, and the card is not spent", async () => {
    serve(async () => json(INTENT));
    vi.mocked(api.applyVoiceBatch)
      .mockRejectedValueOnce(new ApiError(409, "changed", { code: "journal_entry_conflict", message: "changed" }, true))
      .mockResolvedValueOnce(APPLIED);
    mount();
    await reviewTyped();
    fireEvent.click(confirmButton());
    expect((await screen.findByRole("alert")).textContent).toContain("The journal entry changed on another device. Nothing was saved.");
    expect((screen.getByLabelText("Amount (ml)") as HTMLInputElement).closest("fieldset")?.disabled).toBe(false);
    fireEvent.click(confirmButton());
    await waitFor(() => expect(api.applyVoiceBatch).toHaveBeenCalledTimes(2));
    expect(keyOf(1)).toBe(keyOf(0));
  });

  it.each([false, true])("a lost voice save can leave and reopen without reparsing (parked=%s)", async (parked) => {
    const parsed = serve(async () => json(INTENT));
    let reject!: (error: Error) => void;
    vi.mocked(api.applyVoiceBatch).mockImplementationOnce(() => new Promise((_, fail) => { reject = fail; }))
      .mockResolvedValue(APPLIED);
    mount(); await reviewTyped(); fireEvent.click(confirmButton());
    await waitFor(() => expect(api.applyVoiceBatch).toHaveBeenCalledTimes(1));
    expect(screen.queryByRole("button", { name: "Close" })).toBeNull();
    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
    expect(screen.queryByRole("button", { name: "Leave form" })).toBeNull();
    await act(async () => { reject(new NetworkError()); });
    await screen.findByRole("button", { name: "Retry" });
    if (parked) {
      vi.mocked(api.applyVoiceBatch).mockRejectedValueOnce(new ApiError(409, "Fixture spent attempt", undefined, true));
      fireEvent.click(screen.getByRole("button", { name: "Retry" }));
      await screen.findByText(/This attempt can't be retried/);
    }
    const sends = vi.mocked(api.applyVoiceBatch).mock.calls.length;
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    fireEvent.click(await screen.findByRole("button", { name: "Leave form" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    fireEvent.click(screen.getByRole("button", { name: "Open voice" }));
    expect((await screen.findByLabelText("Amount (ml)")).closest("fieldset")).toHaveProperty("disabled", true);
    expect(parsed).toHaveLength(1);
    expect(api.applyVoiceBatch).toHaveBeenCalledTimes(sends);
    if (parked) {
      expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
      fireEvent.click(screen.getByRole("button", { name: "Close" }));
      expect(await screen.findByRole("button", { name: "Leave form" })).toBeTruthy();
    } else {
      fireEvent.click(screen.getByRole("button", { name: "Retry" }));
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
      expect(vi.mocked(api.applyVoiceBatch).mock.calls[1]).toEqual(vi.mocked(api.applyVoiceBatch).mock.calls[0]);
    }
  });

  it("a newly parsed proposal gets a new key", async () => {
    serve(async () => json(INTENT));
    vi.mocked(api.applyVoiceBatch).mockResolvedValue(APPLIED);
    mount();
    await reviewTyped();
    fireEvent.click(confirmButton());
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    fireEvent.click(screen.getByRole("button", { name: "Open voice" }));
    await reviewTyped();
    fireEvent.click(confirmButton());
    await waitFor(() => expect(api.applyVoiceBatch).toHaveBeenCalledTimes(2));
    expect(keyOf(1)).not.toBe(keyOf(0));
  });

  it("closing the dialog releases its model", async () => {
    serve(async () => json(INTENT));
    mount();
    await screen.findByRole("dialog");
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(releaseLocalSpeech).toHaveBeenCalled();
  });

  it("saving releases its model and offers Undo", async () => {
    serve(async () => json(INTENT));
    vi.mocked(api.applyVoiceBatch).mockResolvedValue(APPLIED);
    const onceOnly = watchOneRefetch(mount(), "fam_demo", "measurements");
    await reviewTyped();
    fireEvent.click(confirmButton());
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await onceOnly();
    expect(releaseLocalSpeech).toHaveBeenCalled();
    expect(toast.success).toHaveBeenCalledWith(expect.any(String), expect.objectContaining({ action: expect.objectContaining({ label: "Undo" }) }));
  });

  it("a refused Undo still reads the list again, because the row may be gone already", async () => {
    serve(async () => json(INTENT));
    vi.mocked(api.applyVoiceBatch).mockResolvedValue(APPLIED);
    vi.spyOn(api, "deleteMeasurement").mockRejectedValue(new ApiError(404, "not found"));
    const qc = mount();
    await reviewTyped();
    fireEvent.click(confirmButton());
    await waitFor(() => expect(toast.success).toHaveBeenCalled());
    const { action } = vi.mocked(toast.success).mock.calls[0][1] as unknown as { action: { onClick: () => void } };
    watchOneRefetch(qc, "fam_demo", "measurements");
    await act(async () => action.onClick());
    await waitFor(() => expect(toast.error).toHaveBeenCalled());
    await waitFor(() => expect(qc.getQueryState(["measurements", "fam_demo", "echo-probe"])?.dataUpdateCount).toBe(2));
  });

  // Whose journal is the login's own comes from the roster, never from "nobody" (null) while it is
  // loading, which would let a note for the person's own journal leave as plain text.
  it("a dictated note waits for the people list, and saves nothing when the list can't load", async () => {
    serve(async () => json({ ...INTENT, actions: [{ ...INTENT.actions[0], kind: "journal", journal_text: "Slept badly", journal_tags: [] }] }));
    vi.mocked(api.applyVoiceBatch).mockResolvedValue(APPLIED);
    const qc = mount();
    await reviewTyped();
    // A list from before this login was linked to its person must not decide.
    qc.setQueryData(["members", "fam_demo"], demoMembers.map((m) => ({ ...m, user_id: null })));
    fireEvent.click(confirmButton());
    await waitFor(() => expect(api.applyVoiceBatch).toHaveBeenCalledTimes(1));
    expect(vi.mocked(api.applyVoiceBatch).mock.calls[0][3]).toEqual({ sealAuthorUserId: demoMe.id, sealMemberId: "mem_self" });
    cleanup();

    const fetchSpy = vi.mocked(globalThis.fetch);
    const served = fetchSpy.getMockImplementation()!;
    let answer!: (r: Response) => void;
    fetchSpy.mockImplementation(async (input, init) =>
      fetchUrl(input).pathname.endsWith("/members") ? new Promise<Response>((r) => { answer = r; }) : served(input, init));
    qc.clear();
    const second = mount();
    second.removeQueries({ queryKey: ["members", "fam_demo"], exact: true });
    await reviewTyped();
    fireEvent.click(confirmButton());
    await new Promise((r) => setTimeout(r, 20));
    expect(api.applyVoiceBatch).toHaveBeenCalledTimes(1);
    answer({ ok: false, status: 503, statusText: "busy", headers: new Headers(), json: async () => ({ detail: "busy" }) } as unknown as Response);
    expect((await screen.findByRole("alert")).textContent).toContain("Couldn't load your people. Check your connection and try again.");
    expect(api.applyVoiceBatch).toHaveBeenCalledTimes(1);

    fireEvent.click(confirmButton());
    await waitFor(() => expect(answer).toBeTruthy());
    await new Promise((r) => setTimeout(r, 20));
    answer(json(demoMembers));
    await waitFor(() => expect(api.applyVoiceBatch).toHaveBeenCalledTimes(2));
    expect(vi.mocked(api.applyVoiceBatch).mock.calls[1][3]).toEqual({ sealAuthorUserId: demoMe.id, sealMemberId: "mem_self" });
  });

  it("a replay also releases its model", async () => {
    serve(async () => json(INTENT));
    vi.mocked(api.applyVoiceBatch).mockResolvedValue({ results: [], idempotent_replay: true });
    mount();
    await reviewTyped();
    fireEvent.click(confirmButton());
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(releaseLocalSpeech).toHaveBeenCalled();
  });

  it("a refused apply shows its reason and leaves the card for retry", async () => {
    serve(async () => json(INTENT));
    vi.mocked(api.applyVoiceBatch).mockRejectedValue(new ApiError(422, "bad", undefined, true));
    mount();
    await reviewTyped();
    fireEvent.click(confirmButton());
    expect((await screen.findByRole("alert")).textContent).toContain("bad");
    expect(toast.warning).not.toHaveBeenCalled();
    expect(confirmButton()).toBeTruthy();
  });

  it("a typed measurement refusal shows the unit-aware sentence and keeps the card", async () => {
    serve(async () => json(INTENT));
    const refusal = {
      code: "measurement_value_out_of_bounds", metric_type: "weight", field: "value",
      entered_unit: "kg", allowed_units: ["kg", "lb", "st", "g"], min: 0.2, max: 650,
    };
    vi.mocked(api.applyVoiceBatch).mockRejectedValue(new ApiError(422, "Request failed (422)", refusal, true));
    mount();
    await reviewTyped();
    fireEvent.click(confirmButton());
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain(measurementRefusalMessage(refusal as never));
    expect(toast.success).not.toHaveBeenCalled();
    expect(confirmButton()).toBeTruthy();
  });

});
