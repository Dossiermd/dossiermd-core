import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Keyboard, Mic, Square, WifiOff } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { VoiceReviewCard } from "@/components/VoiceReviewCard";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Spinner } from "@/components/ui/feedback";
import { Textarea } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { api, ApiError, NetworkError, sessionEpoch, LOCAL_PHI_CLEARED_EVENT } from "@/lib/api";
import { measurementServerRefusal } from "@/lib/measurementBounds";
import { isJournalConflict, JOURNAL_UNREADABLE_COPY } from "@/lib/journal";
import { LocalWriteRefusal, useFormWrite } from "@/lib/useFormWrite";
import { FormWriteError } from "@/components/FormWriteError";
import { LeaveFormDialog } from "@/components/LeaveFormDialog";
import { useAuth } from "@/providers/AuthProvider";
import { applyFamilyEvent, ownWrite } from "@/lib/realtime";
import {
  localSpeechAvailable,
  localSpeechDecided,
  localSpeechReady,
  localSpeechSupported,
  releaseLocalSpeech,
  setLocalSpeechConsent,
  transcribeLocally,
} from "@/lib/speech";
import {
  savedMessage,
  transcribeHints,
  VOICE_RESOURCE,
  voiceTimeZone,
  type VoiceApplyRequest,
  type VoiceIntentOut,
} from "@/lib/voice";
import { MAX_CLIP_MS, initialGate, meterLevel, rmsOf, stepGate } from "@/lib/voiceCapture";
import { useActiveMember } from "@/providers/ActiveMemberProvider";
import { useUnit } from "@/providers/UnitProvider";

type Phase = "idle" | "recording" | "working" | "review" | "applying";

/** voice needs the server to understand what was said. */
export const VOICE_OFFLINE_COPY =
  "Voice logging needs a connection. You can still log from the page itself.";

// Resources whose reminders a new row can satisfy — the bell and the calendar re-read them.
const REMINDER_RESOURCES = new Set(["measurements", "supplements", "sleep", "journal"]);

/** Delete one row a voice save created, through that resource's own DELETE. A journal merge created nothing and is never undone. */
function deleteCreated(
  qc: ReturnType<typeof useQueryClient>,
  familyId: string,
  resource: string,
  id: string,
): Promise<unknown> {
  const deletes: Record<string, ((familyId: string, id: string) => Promise<unknown>) | undefined> = {
    measurements: api.deleteMeasurement,
    supplements: api.deleteSupplementIntake,
    sleep: api.deleteSleep,
    doses: api.deleteDose,
    episodes: api.deleteEpisode,
    nutrition: api.deleteFood,
    workouts: api.deleteWorkout,
  };
  const del = deletes[resource];
  return del ? ownWrite(qc, familyId, resource, () => del(familyId, id)) : Promise.resolve();
}

/**
 * Hands-free VOICE ASSISTANT — the whole record → transcribe → parse → confirm → apply loop
 * in one controlled dialog. Audio is captured with MediaRecorder (stopping on its own after a
 * pause — `lib/voiceCapture.ts`) and transcribed in TIERS:
 *
 *   1. ON-DEVICE (`lib/speech.ts`) — whisper-large-v3-turbo on WebGPU. The audio never leaves
 *      the browser. Needs WebGPU, weights hosted on our origin (probed first), and a one-time
 *      download the user opts into.
 *   2. `POST /voice/transcribe` — the configured Whisper service. In-deployment services
 *      receive validated non-private regimen hints; external services receive only audio,
 *      and require the operator's external-AI opt-in.
 *   3. Type instead — always available, so the feature works with no mic, no WebGPU and no
 *      transcription service (the endpoint 503s).
 *
 * A tier is only skipped on an EXPLICIT failure, never silently. The text is parsed into
 * PROPOSED actions and nothing is saved until the user confirms (confirm always).
 * Voice needs a connection. Twin: Android `ui/VoiceAssistant.kt`, iOS
 * `Screens/VoiceAssistant.swift` (both on-device only).
 */
export function VoiceAssistantDialog({
  open,
  onOpenChange,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const { activeUnit } = useUnit();
  const familyId = activeUnit?.id;
  const { members, activeMemberId } = useActiveMember();
  const qc = useQueryClient();
  const { user } = useAuth();
  const [confirmLeave, setConfirmLeave] = useState(false);

  const [phase, setPhase] = useState<Phase>("idle");
  const [workingLabel, setWorkingLabel] = useState("Transcribing…");
  const [intent, setIntent] = useState<VoiceIntentOut | null>(null);
  // Bumped per parse so the confirm card remounts with fresh edit state.
  const [intentSeq, setIntentSeq] = useState(0);
  const [typedText, setTypedText] = useState("");
  const [textMode, setTextMode] = useState(false);
  const [serviceUnavailable, setServiceUnavailable] = useState(false);
  const [offline, setOffline] = useState(false);
  const [applyError, setApplyError] = useState<string | null>(null);
  const [rereading, setRereading] = useState(false);
  // Offer the on-device tier only where it could run, hasn't been decided yet, AND the weights
  // are actually hosted (probed once per session — a half-mirrored bucket never prompts).
  const [offerLocal, setOfferLocal] = useState(false);
  const [localAvailable, setLocalAvailable] = useState(false);
  const [checkingLocal, setCheckingLocal] = useState(false);
  const [micError, setMicError] = useState<string | null>(null);
  const [level, setLevel] = useState(0);

  const recorderRef = useRef<MediaRecorder | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const chunksRef = useRef<Blob[]>([]);
  const autoStopRef = useRef<number | null>(null);
  const meterRef = useRef<number | null>(null);
  const audioCtxRef = useRef<AudioContext | null>(null);
  // A monotonically-increasing "session" token. Because the dialog is mounted once (controlled),
  // the instance + refs + in-flight promises persist across open/close — so every async step
  // (getUserMedia, transcribe, parse) captures the session it started in and bails if it's since
  // been superseded (a new recording) or invalidated (dialog closed). `cleanup` bumps it.
  const sessionRef = useRef(0);
  const newSession = () => ++sessionRef.current;
  const isStale = (session: number) => sessionRef.current !== session;

  // The person's regimen names bias the server tier's Whisper ("levothyroxine"). Fetched while
  // the dialog is open; recording never waits for it.
  const regimen = useQuery({
    queryKey: ["supplements", familyId, activeMemberId, "voice-hints"],
    queryFn: () => api.listSupplements(familyId!, { member_id: activeMemberId }),
    enabled: open && !!familyId && !!activeMemberId,
    staleTime: 5 * 60_000,
  });
  const hints = transcribeHints(regimen.data ?? []);
  const hintsRef = useRef(hints);
  hintsRef.current = hints;

  const serverSpeech = useQuery({
    queryKey: ["voice-status"],
    queryFn: api.voiceAvailable,
    enabled: open && !offline,
    retry: false,
    staleTime: 0,
    refetchOnMount: "always",
  });

  const stopStream = () => {
    streamRef.current?.getTracks().forEach((t) => t.stop());
    streamRef.current = null;
  };
  const stopMeter = () => {
    if (meterRef.current != null) {
      window.clearInterval(meterRef.current);
      meterRef.current = null;
    }
    const ctx = audioCtxRef.current;
    audioCtxRef.current = null;
    if (ctx) void ctx.close().catch(() => {});
    setLevel(0);
  };
  const clearAutoStop = () => {
    if (autoStopRef.current != null) {
      window.clearTimeout(autoStopRef.current);
      autoStopRef.current = null;
    }
  };
  const stopRecording = () => {
    clearAutoStop();
    stopMeter();
    const rec = recorderRef.current;
    if (rec && rec.state !== "inactive") rec.stop(); // fires onstop → transcribe
  };

  // Full teardown — used on close and unmount so a live mic never leaks past the dialog, and no
  // abandoned clip transcribes into a stale confirm card. Invalidates the session first, detaches
  // the recorder handlers (a late `stop` must not rebuild a blob or re-enter the flow), stops the
  // recorder, drops buffered chunks, and stops every mic track.
  const cleanup = () => {
    sessionRef.current += 1;
    clearAutoStop();
    stopMeter();
    const rec = recorderRef.current;
    if (rec) {
      rec.onstop = null;
      rec.ondataavailable = null;
      if (rec.state !== "inactive") rec.stop();
    }
    recorderRef.current = null;
    chunksRef.current = [];
    stopStream();
  };
  useEffect(
    () => () => {
      cleanup();
      // Over a gigabyte of model weights live in the worker — don't pin them for the whole
      // session for a feature used a few times a day. The browser cache keeps the DOWNLOAD.
      releaseLocalSpeech();
    },
    [],
  );

  // Reset to a clean idle each time the dialog opens (picks up a newly-configured service).
  useEffect(() => {
    if (!open || applyWrite.snapshot) return;
    setPhase("idle");
    setIntent(null);
    setTypedText("");
    setTextMode(false);
    setServiceUnavailable(false);
    setMicError(null);
    setApplyError(null);
    setRereading(false);
    setOffline(typeof navigator !== "undefined" && navigator.onLine === false);
    let live = true;
    setLocalAvailable(false);
    setOfferLocal(false);
    setCheckingLocal(localSpeechSupported());
    if (localSpeechSupported()) {
      void localSpeechAvailable().then((ok) => {
        if (!live) return;
        setLocalAvailable(ok);
        setOfferLocal(ok && !localSpeechDecided());
        setCheckingLocal(false);
      });
    }
    return () => {
      live = false;
    };
  }, [open]);

  // Coming back online clears the offline notice; going offline mid-flow shows it.
  useEffect(() => {
    if (!open) return;
    const on = () => setOffline(false);
    const off = () => setOffline(true);
    window.addEventListener("online", on);
    window.addEventListener("offline", off);
    return () => {
      window.removeEventListener("online", on);
      window.removeEventListener("offline", off);
    };
  }, [open]);

  // The saved rows themselves are refreshed by `ownWrite`.
  const refreshReminders = (fid: string, resources: string[]) => {
    if (resources.some((r) => REMINDER_RESOURCES.has(r))) {
      void qc.invalidateQueries({ queryKey: ["events", fid] });
      void qc.invalidateQueries({ queryKey: ["notifications", fid] });
    }
  };

  const applyWrite = useFormWrite<{ actions: VoiceApplyRequest[] }, Awaited<ReturnType<typeof api.applyVoiceBatch>>>({
    owner: { epoch: sessionEpoch(), userId: user?.id ?? "", familyId: familyId ?? "", subjectId: activeMemberId ?? "", endpoint: "voice-intent/apply-batch" },
    // A typed measurement refusal reads with the canonical unit-aware sentence.
    failureMessage: (error) => error instanceof ApiError && error.status === 422
      ? measurementServerRefusal(error.detail)?.message ?? error.message
      : null,
    // A dictated note for the signed-in person's own journal leaves sealed (api `sealVoiceJournalAction`).
    // Whose journal is the login's own comes from the people roster (ActiveMemberProvider's
    // ["members", familyId] query). A dictated note reads it again first, because a list from before this login
    // was linked to its person would send the words unsealed.
    send: async (snapshot) => {
      const fid = snapshot.owner.familyId;
      let roster: typeof members | undefined;
      if (snapshot.body.actions.some((a) => a.kind === "journal" && a.journal_text?.trim())) {
        try {
          roster = await qc.fetchQuery({ queryKey: ["members", fid], queryFn: () => api.listMembers(fid), staleTime: 0, networkMode: "always" });
        } catch {
          throw new LocalWriteRefusal("Couldn't load your people. Check your connection and try again.");
        }
      }
      try {
        const changes = snapshot.body.actions.flatMap((a) => (a.kind === "unknown" ? [] : [VOICE_RESOURCE[a.kind]]));
        return { outcome: "confirmed", result: await ownWrite(qc, fid, [...new Set(changes)], () =>
          api.applyVoiceBatch(fid, snapshot.body, snapshot.key, {
            sealAuthorUserId: user?.id ?? null,
            sealMemberId: roster ? roster.find((m) => m.user_id === user?.id)?.id ?? null : undefined,
          }), (out) => !out.idempotent_replay) };
      } catch (err) {
        // The whole batch was refused and no receipt was spent. Each send reads the day and seals
        // the note onto it again, so confirming again adds it to what is saved now.
        if ((err as { detail?: { code?: unknown } | null }).detail?.code === "journal_entry_unreadable")
          throw new LocalWriteRefusal(JOURNAL_UNREADABLE_COPY.refused);
        if (isJournalConflict(err)) throw new LocalWriteRefusal("The journal entry changed on another device. Nothing was saved.");
        throw err;
      }
    },
    onAcknowledged: (ack, snapshot) => {
      if (ack.outcome !== "confirmed") return;
      const out = ack.result;
      const fid = snapshot.owner.familyId;
      if (out.idempotent_replay) {
        // This exact confirm already went through (a retry after a lost response).
        toast.success(savedMessage([], true));
        cleanup(); releaseLocalSpeech(); onOpenChange(false);
        return;
      }
      const resources = [...new Set(out.results.map((r) => r.resource))];
      refreshReminders(fid, resources);
      const created = out.results.flatMap((r) => r.created_ids.map((id) => ({ resource: r.resource, id })));
      const onlyJournal = out.results.every((r) => r.kind === "journal");
      const hasJournal = out.results.some((r) => r.kind === "journal");
      toast.success(savedMessage(out.results, false), {
        description:
          hasJournal && !onlyJournal ? "Journal notes stay — edit them on the Journal page." : undefined,
        action:
          created.length > 0
            ? {
                label: "Undo",
                onClick: () => {
                  void (async () => {
                    const settled = await Promise.allSettled(
                      created.map((c) => deleteCreated(qc, fid, c.resource, c.id)),
                    );
                    refreshReminders(fid, resources);
                    // `ownWrite` reads nothing again after a refusal, but the row may be gone already.
                    const refused = created.filter((_, i) => settled[i].status === "rejected");
                    for (const r of new Set(refused.map((c) => c.resource))) applyFamilyEvent(qc, fid, r);
                    if (settled.some((s) => s.status === "rejected")) {
                      toast.error("Couldn't undo everything — remove it from the page instead.");
                    } else {
                      toast.success("Undone.");
                    }
                  })();
                },
              }
            : undefined,
      });
      cleanup(); releaseLocalSpeech(); onOpenChange(false);
    },

  });

  /**
   * Parse `text`. A "reread" (the card's Re-read) keeps the card on screen, edits intact, until
   * the new parse lands — a failure leaves it exactly as it was.
   */
  const parseText = async (text: string, session: number, mode: "fresh" | "reread" = "fresh") => {
    if (!familyId) return;
    if (mode === "reread") {
      setRereading(true);
      setApplyError(null);
    } else {
      setWorkingLabel("Understanding…");
      setPhase("working");
    }
    try {
      const out = await api.parseVoiceIntent(familyId, {
        text,
        member_id: activeMemberId || null,
        tz: voiceTimeZone(),
      });
      if (isStale(session)) return; // dialog closed / restarted while parsing
      applyWrite.clear();
      setRereading(false);
      setApplyError(null);
      setIntent(out);
      setIntentSeq((n) => n + 1);
      setPhase("review");
    } catch (e) {
      if (isStale(session)) return;
      setRereading(false);
      if (e instanceof NetworkError) {
        if (mode === "reread") setApplyError(VOICE_OFFLINE_COPY);
        else {
          setOffline(true);
          setPhase("idle");
        }
        return;
      }
      toast.error(e instanceof ApiError ? e.message : "Couldn't understand that.");
      if (mode === "fresh") setPhase("idle");
    }
  };

  const transcribeAndParse = async (blob: Blob, session: number) => {
    setWorkingLabel("Transcribing…");
    setPhase("working");
    let text: string;
    // TIER 1 — on-device. Best privacy, but only where WebGPU exists, the weights are hosted,
    // and the user has accepted the one-time download. Any failure falls through to the server
    // tier rather than stranding the user.
    if (localSpeechReady() && (await localSpeechAvailable())) {
      try {
        const local = await transcribeLocally(blob, (p) => {
          if (isStale(session)) return;
          setWorkingLabel(
            p.status === "downloading"
              ? `Downloading voice model${p.pct != null ? ` ${p.pct}%` : ""}…`
              : p.status === "loading"
                ? "Starting voice model…"
                : "Transcribing on this device…",
          );
        });
        if (isStale(session)) return;
        if (local) {
          await parseText(local, session);
          return;
        }
      } catch {
        if (isStale(session)) return;
        setWorkingLabel("Transcribing…"); // fall through to the server tier
      }
    }
    try {
      text = (await api.transcribeAudio(familyId!, blob, hintsRef.current)).text.trim();
    } catch (e) {
      if (isStale(session)) return; // dialog closed while the upload was in flight
      if (e instanceof NetworkError) {
        setOffline(true);
        setPhase("idle");
        return;
      }
      if (e instanceof ApiError && (e.status === 404 || e.status === 503)) {
        // Neither tier could transcribe this clip — keep the typed entry path available.
        setServiceUnavailable(true);
        setTextMode(true);
        setPhase("idle");
        return;
      }
      toast.error(e instanceof ApiError ? e.message : "Couldn't transcribe the audio.");
      setPhase("idle");
      return;
    }
    if (isStale(session)) return;
    if (!text) {
      toast.message("I didn't catch that — please try again.");
      setPhase("idle");
      return;
    }
    await parseText(text, session);
  };

  /** Level meter + silence auto-stop off an AnalyserNode. Best-effort: with no Web Audio the
   *  15-second cap still ends the take. */
  const startMeter = (stream: MediaStream, session: number) => {
    const Ctx: typeof AudioContext | undefined =
      window.AudioContext ?? (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!Ctx) return;
    try {
      const ctx = new Ctx();
      audioCtxRef.current = ctx;
      const analyser = ctx.createAnalyser();
      analyser.fftSize = 2048;
      ctx.createMediaStreamSource(stream).connect(analyser);
      const buf = new Float32Array(analyser.fftSize);
      let gate = initialGate(performance.now());
      meterRef.current = window.setInterval(() => {
        if (isStale(session)) return;
        analyser.getFloatTimeDomainData(buf);
        const rms = rmsOf(buf);
        const step = stepGate(gate, rms, performance.now());
        gate = step.state;
        setLevel(meterLevel(rms));
        if (step.stop) stopRecording();
      }, 50);
    } catch {
      stopMeter();
    }
  };

  const startRecording = async () => {
    setMicError(null);
    if (typeof navigator !== "undefined" && navigator.onLine === false) {
      setOffline(true);
      return;
    }
    const session = newSession(); // this recording's session token
    const md = navigator.mediaDevices;
    if (!md?.getUserMedia) {
      setMicError("Microphone recording isn't available here — you can type your entry instead.");
      setTextMode(true);
      return;
    }
    let stream: MediaStream;
    try {
      stream = await md.getUserMedia({ audio: true });
    } catch {
      if (isStale(session)) return; // dialog closed while the permission prompt was up
      setMicError("Microphone access was blocked — you can type your entry instead.");
      setTextMode(true);
      return;
    }
    // The dialog may have been closed while getUserMedia was pending — stop the just-granted
    // mic immediately rather than leaving it hot (stuck red indicator) in the background.
    if (isStale(session)) {
      stream.getTracks().forEach((t) => t.stop());
      return;
    }
    let rec: MediaRecorder;
    try {
      rec = new MediaRecorder(stream);
    } catch {
      // No MediaRecorder / unsupported mime — don't leave the mic open; offer typing instead.
      stream.getTracks().forEach((t) => t.stop());
      setMicError("Recording isn't supported in this browser — you can type your entry instead.");
      setTextMode(true);
      return;
    }
    streamRef.current = stream;
    chunksRef.current = [];
    recorderRef.current = rec;
    rec.ondataavailable = (e) => {
      if (e.data.size) chunksRef.current.push(e.data);
    };
    rec.onstop = () => {
      stopStream();
      // A stop fired after the session was abandoned (close mid-recording): drop the clip and
      // never enter the transcribe/parse flow — otherwise a stale confirm card pops post-close.
      if (isStale(session)) {
        chunksRef.current = [];
        return;
      }
      const blob = new Blob(chunksRef.current, { type: rec.mimeType || "audio/webm" });
      chunksRef.current = [];
      if (blob.size === 0) {
        setPhase("idle");
        return;
      }
      void transcribeAndParse(blob, session);
    };
    rec.start();
    setPhase("recording");
    startMeter(stream, session);
    // The hard cap, independent of the meter (a throttled background tab still stops).
    autoStopRef.current = window.setTimeout(stopRecording, MAX_CLIP_MS);
  };

  const handleOpenChange = (next: boolean) => {
    // TWIN: Android/iOS VoiceAssistant — unresolved attempts retain their edits, while
    // only a request in flight blocks dismissal and its leave confirmation.
    if (!next && applyWrite.busy) return;
    if (!next && applyWrite.unconfirmed) { setConfirmLeave(true); return; }
    if (!next) {
      cleanup();
      // Also on close, not only on unmount: AppShell keeps this dialog mounted for the whole
      // session, so the weights — and a model download stalled inside the worker — stayed pinned.
      releaseLocalSpeech();
    }
    onOpenChange(next);
  };

  // "Start over" keeps whatever was typed: in text mode the entry is still there to fix.
  const backToIdle = () => {
    sessionRef.current += 1; // drop an in-flight Re-read
    setRereading(false);
    setIntent(null);
    setApplyError(null);
    setPhase("idle");
  };

  const canRecord = (!serverSpeech.isFetching && serverSpeech.data === true) || (localAvailable && localSpeechReady());
  const checkingSpeech = !canRecord && (serverSpeech.isPending || serverSpeech.isFetching || checkingLocal);
  const transcriptionUnavailable = serviceUnavailable || (!checkingSpeech && !canRecord && !offerLocal);
  const showTextEntry = textMode || transcriptionUnavailable;

  useEffect(() => {
    const clear = () => { cleanup(); setIntent(null); setTypedText(""); setPhase("idle"); setConfirmLeave(false); };
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    return () => window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <>
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent hideClose={applyWrite.busy}>
        <DialogHeader>
          <DialogTitle>Voice quick-entry</DialogTitle>
          <DialogDescription>
            Say what to log — a supplement, a reading, sleep, water, a dose, your mood, a symptom,
            food or exercise. Nothing is saved until you confirm.
          </DialogDescription>
        </DialogHeader>

        <div className="mt-2">
          {offline && phase === "idle" ? (
            <div className="flex flex-col items-center gap-3 py-6 text-center">
              <WifiOff className="size-7 text-muted-foreground" aria-hidden />
              <p role="status" className="max-w-xs text-sm">
                {VOICE_OFFLINE_COPY}
              </p>
              <Button
                variant="outline"
                size="sm"
                onClick={() => setOffline(typeof navigator !== "undefined" && navigator.onLine === false)}
              >
                Try again
              </Button>
            </div>
          ) : (
            <>
              {phase === "idle" && (
                <div className="space-y-4">
                  {transcriptionUnavailable && (
                    <p role="status" className="rounded-xl bg-muted px-3 py-2 text-sm text-muted-foreground">
                      Voice entry isn't available right now — you can type it instead.
                    </p>
                  )}
                  {micError && (
                    <p role="alert" className="text-sm text-destructive">
                      {micError}
                    </p>
                  )}
                  {offerLocal && !showTextEntry && (
                    <div className="rounded-xl bg-muted px-3 py-2 text-sm">
                      <p className="font-medium">Transcribe on this device?</p>
                      <p className="mt-0.5 text-muted-foreground">
                        Downloads a voice model — about 1.5 GB, downloaded once and cached. Your
                        recording is then transcribed here and never leaves this device.
                      </p>
                      <div className="mt-2 flex gap-2">
                        <Button
                          type="button"
                          size="sm"
                          onClick={() => {
                            setLocalSpeechConsent(true);
                            setOfferLocal(false);
                          }}
                        >
                          Download and use
                        </Button>
                        <Button
                          type="button"
                          size="sm"
                          variant="outline"
                          onClick={() => {
                            setLocalSpeechConsent(false);
                            setOfferLocal(false);
                          }}
                        >
                          Not now
                        </Button>
                      </div>
                    </div>
                  )}

                  {showTextEntry ? (
                    <form
                      className="space-y-3"
                      onSubmit={(e) => {
                        e.preventDefault();
                        const t = typedText.trim();
                        if (t) void parseText(t, newSession());
                      }}
                    >
                      <Field label="Type your entry" htmlFor="voice-typed">
                        <Textarea
                          id="voice-typed"
                          rows={2}
                          maxLength={500}
                          value={typedText}
                          onFocus={() => setTextMode(true)}
                          onChange={(e) => {
                            setTextMode(true);
                            setTypedText(e.target.value);
                          }}
                          placeholder={'e.g. "slept 7 hours" or "10 units of insulin"'}
                        />
                      </Field>
                      <div className="flex gap-2">
                        {canRecord && !serviceUnavailable && (
                          <Button
                            type="button"
                            variant="outline"
                            onClick={() => {
                              setTextMode(false);
                              setMicError(null);
                            }}
                          >
                            <Mic /> Use mic
                          </Button>
                        )}
                        <Button type="submit" className="flex-1" disabled={!typedText.trim()}>
                          Continue
                        </Button>
                      </div>
                    </form>
                  ) : (
                    <div className="flex flex-col items-center gap-4 py-4">
                      {canRecord ? (
                        <button
                          type="button"
                          onClick={startRecording}
                          aria-label="Start recording"
                          className="flex size-20 items-center justify-center rounded-full bg-primary text-primary-foreground shadow-sm transition-opacity hover:opacity-90 [&_svg]:size-8"
                        >
                          <Mic />
                        </button>
                      ) : checkingSpeech ? (
                        <p role="status" className="text-sm text-muted-foreground">Checking voice entry…</p>
                      ) : null}
                      {canRecord && (
                        <p className="max-w-xs text-center text-sm text-muted-foreground">
                          Tap the mic and speak — e.g. &ldquo;I took my vitamin D&rdquo; or &ldquo;weight
                          is 82 kilos&rdquo;.
                        </p>
                      )}
                      <Button variant="ghost" size="sm" onClick={() => setTextMode(true)}>
                        <Keyboard /> Type instead
                      </Button>
                    </div>
                  )}
                </div>
              )}

              {phase === "recording" && (
                <div className="flex flex-col items-center gap-4 py-6">
                  <span
                    className="relative flex size-20 items-center justify-center rounded-full bg-clay/15 text-clay [&_svg]:size-8"
                    aria-hidden
                  >
                    <span className="absolute inset-0 animate-ping rounded-full bg-clay/20" />
                    <Mic />
                  </span>
                  {/* Decorative: the status line below is the accessible signal. */}
                  <div aria-hidden className="h-2 w-40 overflow-hidden rounded-full bg-muted">
                    <div
                      className="h-full rounded-full bg-clay transition-[width]"
                      style={{ width: `${Math.round(level * 100)}%` }}
                    />
                  </div>
                  <p role="status" aria-live="assertive" className="text-sm font-medium">
                    Listening… speak now
                  </p>
                  <Button variant="destructive" onClick={stopRecording}>
                    <Square /> Stop
                  </Button>
                  <p className="text-xs text-muted-foreground">
                    Recording stops when you pause, or after 15 seconds.
                  </p>
                </div>
              )}

              {phase === "working" && (
                <div className="flex flex-col items-center gap-3 py-10" role="status" aria-live="polite">
                  <Spinner className="size-7" decorative />
                  <p className="text-sm text-muted-foreground">{workingLabel}</p>
                </div>
              )}
            </>
          )}

          {rereading && (
            <p role="status" aria-live="polite" className="mb-3 flex items-center gap-2 text-sm text-muted-foreground">
              <Spinner className="size-4" decorative /> Re-reading…
            </p>
          )}
          {(phase === "review" || phase === "applying") && intent && familyId && (
            <fieldset disabled={applyWrite.editsLocked} aria-describedby="voice-write-error"><VoiceReviewCard
              key={intentSeq}
              intent={intent}
              familyId={familyId}
              members={members}
              applying={applyWrite.editsLocked || rereading}
              applyError={applyError}
              onConfirm={(bodies) => {
                setApplyError(null);
                const body = { actions: bodies };
                applyWrite.correct(body); void applyWrite.submit(body);
              }}
              onRetry={backToIdle}
              onReread={(text) => void parseText(text, newSession(), "reread")}
            /></fieldset>
          )}
          <FormWriteError id="voice-write-error" write={applyWrite} onRetry={applyWrite.retry} />
        </div>
      </DialogContent>
    </Dialog>
    <LeaveFormDialog open={confirmLeave} onOpenChange={setConfirmLeave} onLeave={() => { cleanup(); onOpenChange(false); }} />
    </>
  );
}
