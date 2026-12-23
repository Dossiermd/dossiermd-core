# Architecture: voice assistant (hands-free logging)

The lowest-friction data-entry path: **speak a log, confirm a card, save.** Feature flag `voice`.
Binding decisions —
**D1** Android speech is strictly ON-DEVICE (never a network recogniser), **D2** web has BOTH an
in-browser Whisper tier and a server tier, **D3** every daily domain is voice-loggable, **D4** no
voice offline, **D5** confirm ALWAYS (no auto-apply, not even behind a setting).

**Grammar** (`app/services/voice_intent.py` + `voice_time.py`, pure, no I/O) — `parse_actions`
returns EVERY proposed action in spoken order (`parse_intent` = the first). Pipeline: `normalise`
(speech-engine noise: "12,500", "5,6", "120/80", "82kg", "5'10", fillers) → spoken cardinals
("one hundred and twenty", colloquial "one twenty", "an hour and a half"; **a number is only
ever a WHOLE token**, so "spo2"/"b12"/"d3" are names) → clause split on and/,/then/but — only
where both sides NAME something, and a merged piece keeps its conjunction → per clause: BP →
water → sleep → dose → vitals → the person's own series → exercise → symptom → journal/mood →
regimen intake → food. Each metric binds the number beside ITS keyword. Units: explicit word,
then magnitude (glucose ≥ 40 → mg/dL, temperature ≥ 45 → °F), then the account preference.
`voice_time.resolve_when` turns "yesterday", "last night", "this morning", "at 8", "7:30 pm",
"2 hours ago", "on Saturday" into an aware time in the CALLER's zone (never the future; a
part-of-day word is a time only in a time phrase — "evening primrose oil" stays a name);
`find_member` resolves "Emma's temperature" / "gave dad…" / "my son's…" (names are Tier-0; a
name counts only in a person position). **Safety rules — the corpus SAFETY set, must stay 100%:**
a negated / skipped / forgotten / merely intended action ("I didn't take my metformin",
"remember to take…", "didn't eat breakfast") and a question ("did I take…") are never proposed:
they come back `unknown` + `reason` (`negated`/`question`) + a `summary` the card SHOWS; a NEW
regimen item needs positive evidence (lexicon, drug suffix, `classify_supplement`, a product
word, or "took MY …"); a generic "took my meds" is `reason=generic` ("which one?"); a bare "had X"
is only a WEAK food, kept only if the catalogue knows every item. Journal prose ("journal: …") is
one diary entry and is never parsed for actions. Pinned by `tests/voice_corpus.py` (single +
multi-action + SAFETY, each replayed through 5 speech-noise variants by
`tests/test_voice_corpus.py`) — add a corpus line before changing the grammar, and probe fresh
held-out phrasings too (the corpus alone was overfitted once). `scripts/voice_eval.py` scores the
whole pipe (TTS → sidecar Whisper → grammar) manually/nightly.

**Endpoints** (`app/api/voice.py`):
- **`POST /families/{id}/voice-intent`** (`require_family_member`; viewer 403, demo denied) —
  writes NOTHING. Resolves the named person (else `member_id`, else self), decrypts THAT person's
  regimen (vocabulary) + reads their custom series names (Tier-0 `custom_metric_names`), parses
  `text` AND the recogniser's `alternatives` (n-best) and keeps the most useful parse — but a
  refusal in the first hypothesis is never overridden by an alternative that dropped the
  "didn't" (and an alternative that heard a negation caps the chosen parse's confidence at 0.5).
  `tz` (account zone, else device) is where "this morning" happens. Per-kind **feature flags**
  gate each action (`_KIND_FLAGS`: a switched-off domain becomes `reason=unavailable`), and a
  journal action passes `require_journal_access(write=True)` (self / never-claimed caregiver
  only — sealed and other people's journals are refused). Food descriptions are split + matched
  by the typed estimate's own `split_food_description`/`resolve_fragments` (no AI, Tier-0).
  Response: `VoiceIntentOut` = `actions[0]` at the top level (older clients) + `actions[]` +
  the `transcript` actually used.
- **`POST /families/{id}/voice-intent/apply-batch`** — the confirmed (possibly edited) actions
  in ONE transaction (all or nothing) through the SAME service functions the UI uses
  (`log_intake`, `create_measurement`, `create_dose`, `create_sleep_entry`,
  `upsert_journal_entry` (**merged** into the day's entry — the upsert replaces, so voice reads
  the day first; not undoable), `create_episode`, `create_food_entries_bulk`
  (`source=text_estimate`), `create_workout_session` (`source="voice"`; distance rides a
  `distance_duration` set — there is no session-level distance)). `Idempotency-Key` makes a
  retried tap a no-op. `occurred_at` is bounded (not future, ≤ 30 days back); day-keyed rows
  (food, journal, workout) use the calendar day in `tz`. `VoiceApplyOut.created_ids` lets the
  client offer **Undo** through each resource's own DELETE. `/voice-intent/apply` = one action.
- **`POST /voice/transcribe`** (user-scoped; `_SELF_SCOPED_WRITES` demo entry) — proxies a clip
  to the sidecar's faster-whisper (`ai/main.py`, warmed at startup — `DM_AI_WHISPER_WARM`).
  Optional `hints` accept only exact names from the caller's active, non-private regimens,
  filtered before decryption. External or unresolved services receive no prompt; audio
  requires `DM_AI_EXTERNAL_ENABLED` there (fail-closed meal-photo host classifier).
  Own timeout `ai_transcribe_timeout`. **`GET /voice/status`** (flag `voice`) answers whether this
  tier can work right now — no URL, an external host without opt-in, an unreachable sidecar, or its
  `/health` saying `transcription: false` (a failed Whisper load; it retries after a 60 s backoff)
  all read false, and a sidecar from before that field reads true — so the web dialog shows the mic
  only when some tier can transcribe and otherwise says "Voice entry isn't available right now".
  A refused transcribe logs `reason=` (category only, never audio or hints). The hosted sidecar runs `large-v3-turbo`
  (the old `small` rested on the false belief that browsers were already on-device).
- **LLM tier (optional, privacy-gated)** — consulted only when the grammar found nothing
  confident (all unknown, or best confidence < 0.6) AND nothing was deliberately refused, and
  only when the AI service is in-deployment or `DM_AI_EXTERNAL_ENABLED` (`app/services/ai_egress.py`).
  Own timeout `ai_voice_timeout`. Every field it returns is re-validated; **the decrypted
  regimen never goes to the LLM** — names are re-matched locally.

**Clients.** Entry points: web header microphone; Android centre + → Just say it and a person's Speak an entry action; iOS toolbar microphone. Holding + on Android/iOS opens the same flow already listening (`autoStart`), subject to the strict on-device and connection gates. Speech-to-text: **web** tiers in-browser Whisper (`web/src/lib/speech.ts` +
`workers/whisper.worker.ts`, WebGPU; weights from the URL in the build arg
`VITE_WHISPER_MODEL_URL`, probed before the one-time download is offered) → `/voice/transcribe` → type-instead,
with a silence auto-stop; the Web Speech API is REJECTED (ships audio to Google). **Android**
uses `SpeechRecognizer.createOnDeviceSpeechRecognizer` only (API 31+, offline-pack download on
33+; older/unsupported → type-instead), partial results, n-best `alternatives`, regimen biasing
(`EXTRA_BIASING_STRINGS`). **iOS** `SFSpeechRecognizer` with `requiresOnDeviceRecognition`,
n-best + `contextualStrings`. The **confirm card** is the same on all three (web
`VoiceReviewCard` in `VoiceAssistantDialog` ↔ Android `ui/VoiceAssistant.kt` ↔ iOS
`Screens/VoiceAssistant.swift`). Its pure logic is a TWIN — change all three together: labels,
headlines, `savedMessage` and the per-row edit model = web `lib/voice.ts` + `lib/voiceDraft.ts` ↔
Android `ui/VoiceCard.kt` ↔ iOS `UI/VoiceCard.swift` (pinned on the same "Alex" vectors by
`voice.test.ts`/`voiceDraft.test.ts` ↔ `VoiceCardTest.kt` ↔ `VoiceCardTests.swift`); capture
helpers (1.6 s silence stop, n-best split, biasing words) = web `lib/voiceCapture.ts` ↔
`ui/VoiceCapture.kt` (+ `recognizerPlan`, error copy) ↔ `UI/VoiceCapture.swift`. The card: one
row per action with a checkbox, per-kind fields, a Type switcher + metric picker, date/time,
person (locked for a regimen-bound supplement), the measurement soft-confirms ("Save anyway"),
an editable transcript with Re-read, refusal summaries shown verbatim, and Undo after save (not
for a journal merge, and it removes only the intake of a voice-created regimen item). Offline → "Voice logging
needs a connection". Android supplement-reminder notifications keep the non-voice
**"✓ Taken" action** (`notify/SupplementActionReceiver`). Deferred: smart speakers (Google
Home/Alexa — PHI egress + OAuth2; the parse/apply endpoints are the seam) — tracked
as an issue.
