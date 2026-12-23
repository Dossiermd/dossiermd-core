import Foundation

// Wire models for the DossierMD API — port of android `data/ApiModels.kt` (part 10:
// in-app feedback + help votes / support tickets / AI assistant / health-history
// intake questionnaire / voice assistant).
// Property names are the JSON keys verbatim (snake_case, no CodingKeys).

// --- in-app feedback + help-article helpfulness (operator-visible, not encrypted) ---

struct FeedbackCreate: Codable, Hashable {
    @DefaultEmptyString var category: String = "other" // bug | idea | praise | other
    var message: String
    var page: String?
}

struct HelpVoteCreate: Codable, Hashable {
    var article_slug: String
    var helpful: Bool
}

// --- support tickets ---

struct SupportTicketOut: Codable, Hashable, Identifiable {
    var id: String
    var subject: String
    var category: String // question | bug | account | data | billing | other
    var status: String // open | pending | resolved | closed
    var priority: String
    var created_at: String
    var last_message_at: String
    // Set when an operator replied since the user last opened the ticket.
    @DefaultFalse var unread: Bool = false
    @DefaultZeroInt var message_count: Int = 0
}

struct SupportMessageOut: Codable, Hashable, Identifiable {
    var id: String
    var author_type: String // "user" | "admin"
    var author_name: String?
    var body: String
    @DefaultFalse var `internal`: Bool = false
    var created_at: String
}

/// Ticket + its full message thread. Opening clears the unread flag server-side.
struct SupportTicketDetailOut: Codable, Hashable, Identifiable {
    var id: String
    var subject: String
    var category: String
    var status: String
    var priority: String
    var created_at: String
    var last_message_at: String
    @DefaultFalse var unread: Bool = false
    @DefaultZeroInt var message_count: Int = 0
    @DefaultEmptyList var messages: [SupportMessageOut] = []
}

struct SupportTicketCreate: Codable, Hashable {
    var subject: String
    @DefaultEmptyString var category: String = "question" // question | bug | account | data | billing | other
    var message: String
}

struct SupportMessageCreate: Codable, Hashable {
    var body: String
}

// --- AI assistant (local RAG over the family's records) ---

struct AssistantMessage: Codable, Hashable {
    var role: String
    var content: String
}

struct AssistantChatRequest: Codable, Hashable {
    var question: String
    @DefaultEmptyList var history: [AssistantMessage] = []
    var thread_id: String?
    var member_id: String?
}

struct AssistantCitation: Codable, Hashable {
    var source: String
    var kind: String
    var source_id: String
}

struct AssistantResponse: Codable, Hashable {
    var answer: String
    @DefaultEmptyList var citations: [AssistantCitation] = []
    @DefaultFalse var used_context: Bool = false
    @DefaultEmptyString var thread_id: String = ""
}

// GET /families/{id}/assistant/status — which answer mode is live (the AI answer disclosure).
struct AssistantStatus: Codable, Hashable {
    @DefaultFalse var configured: Bool = false
    @DefaultFalse var reachable: Bool = false
    var chat_provider: String = "extractive"
    var embed_model: String? = nil
}

// Persisted conversations (Tier-B) — history syncs across devices.
struct AssistantThreadSummary: Codable, Hashable, Identifiable {
    var id: String
    var title: String
    var member_id: String?
    var member_name: String?
    @DefaultZeroInt var message_count: Int = 0
    @DefaultEmptyString var updated_at: String = ""
}

struct AssistantThreadMessage: Codable, Hashable, Identifiable {
    var id: String
    var role: String
    var content: String
    @DefaultEmptyList var citations: [AssistantCitation] = []
    @DefaultEmptyString var sent_at: String = ""
}

struct AssistantThreadDetail: Codable, Hashable, Identifiable {
    var id: String
    var title: String
    var member_id: String?
    var member_name: String?
    @DefaultEmptyList var messages: [AssistantThreadMessage] = []
}

struct AssistantThreadCreate: Codable, Hashable {
    var title: String?
    var member_id: String?
}

struct AssistantThreadRename: Codable, Hashable {
    var title: String
}

// One SSE frame from POST /assistant/chat/stream: type ∈ token|done|error.
struct AssistantStreamEvent: Codable, Hashable {
    var type: String?
    var text: String?
    var thread_id: String?
    var citations: [AssistantCitation]?
    var message: String?
    var code: String? = nil
}

// --- health-history intake (guided questionnaire) -------------------------
// The clients render the wizard GENERICALLY from this catalog (never hardcode questions).
// A group's `kind` decides how it renders: "fields" (a small form → the answers sub-object
// named by the group key), "conditions" (a body-system checklist → conditions[]), "list" (a
// repeatable entry built from `entry_fields` → the answers list named by the group key).
//
// NOTE: the public unauthenticated fill flow (IntakeShareMeta / the /capabilities/intake endpoints)
// is a browser-only surface — iOS mints + shares the link instead (like Android), so those
// DTOs (IntakeShareMeta, IntakePublicSubmitResult) are intentionally omitted here.

struct IntakeConcept: Codable, Hashable {
    var label: String
    var icd10: String?
    var snomed: String?
}

struct IntakeConditionSystem: Codable, Hashable {
    var key: String
    var label: String
    var items: [IntakeConcept]?
}

struct IntakeOption: Codable, Hashable {
    var value: String
    var label: String
}

struct IntakeField: Codable, Hashable, Identifiable {
    var id: String
    var group: String
    var kind: String // choice | multi | text | date | number | bool | concept
    var label: String
    var options: [IntakeOption]?
    var concept_category: String?
    var optional: Bool?
}

struct IntakeGroup: Codable, Hashable {
    var key: String
    var label: String
    var description: String?
    var kind: String // fields | conditions | list
    var questions: [IntakeField]? // kind="fields"
    var by_system: [IntakeConditionSystem]? // kind="conditions"
    var entry_fields: [IntakeField]? // kind="list"
    var screeners: [String]? // questionnaire keys rendered inline (optional)
}

struct IntakeCatalogOut: Codable, Hashable {
    var version: Int
    var groups: [IntakeGroup]
}

// --- the answer payload the wizard assembles + submits (one shot) ---
struct IntakeDemographics: Codable, Hashable {
    var sex: String?
    var birth_date: String?
    var birth_year: Int?
    var blood_type: String?
}

struct IntakeConditionAnswer: Codable, Hashable {
    var label: String
    var display: String?
    var code_system: String?
    var code: String?
}

struct IntakeMedicationAnswer: Codable, Hashable {
    var name: String
    var dose: Double?
    var dose_unit: String?
    var frequency: String?
    var route: String?
}

struct IntakeAllergyAnswer: Codable, Hashable {
    var substance: String
    var type: String? // allergy | intolerance
    var reaction: String?
    var severity: String?
    var code_system: String?
    var code: String?
}

struct IntakeProcedureAnswer: Codable, Hashable {
    var name: String
    var year: Int?
    var facility: String?
}

struct IntakeFamilyHistoryAnswer: Codable, Hashable {
    var condition: String
    var relative: String?
    var hereditary: Bool?
    var inheritance_pattern: String?
    var code_system: String?
    var code: String?
}

struct IntakeImmunizationAnswer: Codable, Hashable {
    var vaccine: String
    var date: String?
}

struct IntakeLifestyle: Codable, Hashable {
    var smoking: String?
    var alcohol: String?
    var exercise: String?
}

struct IntakeScreenerAnswer: Codable, Hashable {
    var key: String
    @DefaultEmptyMap var answers: [String: Int] = [:]
}

// Nil optionals are omitted from the encoded JSON, so an empty domain is simply
// absent from the submitted payload (Gson parity).
struct IntakeAnswers: Codable, Hashable {
    var demographics: IntakeDemographics?
    @DefaultEmptyList var conditions: [IntakeConditionAnswer] = []
    @DefaultEmptyList var medications: [IntakeMedicationAnswer] = []
    @DefaultEmptyList var allergies: [IntakeAllergyAnswer] = []
    @DefaultEmptyList var procedures: [IntakeProcedureAnswer] = []
    @DefaultEmptyList var family_history: [IntakeFamilyHistoryAnswer] = []
    @DefaultEmptyList var immunizations: [IntakeImmunizationAnswer] = []
    var lifestyle: IntakeLifestyle?
    @DefaultEmptyList var screeners: [IntakeScreenerAnswer] = []
}

struct IntakeSubmissionCreate: Codable, Hashable {
    var answers: IntakeAnswers
}

// One submission (GET .../intake-submissions/{id}, and the submit/apply/reject answers).
struct IntakeSubmissionOut: Codable, Hashable, Identifiable {
    var id: String
    var member_id: String
    var status: String // pending | applied | rejected
    var source: String // local | link | invite
    var created_at: String
    var applied_at: String?
    // Non-decrypting per-domain counts for the review UI (how many of each domain).
    var summary: [String: Int]?
    // The decrypted answers exactly as SAVED: a raw dictionary, not `IntakeAnswers` — a
    // legacy row can carry a number, an object or an unknown string as `code_system`, and the typed
    // request model must not fail the read. Read through Screens/IntakeWizard.swift intakeDetailLines.
    // Twin: Android `Map<String, Any?>?`.
    var answers: [String: JSONValue]?
}

// A row of the review list: metadata only, read as D2 keyset pages through
// Data/HistoryPage.swift intakeSubmissionHistory; the answers come from the detail read.
struct IntakeSubmissionSummaryOut: Codable, Hashable, Identifiable {
    var id: String
    var member_id: String
    var status: String
    var source: String
    var created_at: String
    var applied_at: String?
}

struct IntakeLinkCreate: Codable, Hashable {
    @DefaultZeroInt var expires_in_days: Int = 14
    @DefaultTrue var password_protect: Bool = true
    var recipient_email: String?
    // How many submissions the link accepts (server: 1..100). UI/IntakeMessages.swift INTAKE_MAX_USES_DEFAULT.
    var max_uses: Int = 10
}

struct IntakeLinkOut: Codable, Hashable, Identifiable {
    var id: String
    var member_id: String
    // token/url/password are returned ONCE in the create response; the list endpoint
    // omits them (token hashed at rest, password never persisted in the clear).
    var token: String?
    var url: String?
    var password: String?
    @DefaultFalse var password_protected: Bool = false
    @DefaultFalse var emailed: Bool = false
    var expires_at: String
    var created_at: String
    var revoked_at: String?
    var last_used_at: String?
    @DefaultZeroInt var use_count: Int = 0
    // Exhausted once use_count >= max_uses; a legacy link can carry a limit above 100.
    var max_uses: Int
}

// ── Voice assistant ──────────────────────────────────────────────────────────
// iOS transcribes speech ON-DEVICE (SFSpeechRecognizer, requiresOnDeviceRecognition)
// and sends only the TEXT (+ the recogniser's other hypotheses) here for parsing → a
// multi-action confirm card → apply-batch. The user-scoped /voice/transcribe endpoint is NOT
// used by the native apps. See Screens/VoiceAssistant.swift + UI/VoiceCard.swift.
// `metric_type` is String (enum-as-String, like everywhere here). Twin: android ApiModels.kt.

struct VoiceIntentRequest: Codable, Hashable {
    var text: String
    var member_id: String?
    // The recogniser's other hypotheses, best first after `text` (the server caps it at 5).
    var alternatives: [String] = []
    // IANA zone "yesterday"/"this morning" mean in: the account zone, else the device's.
    var tz: String?
}

struct VoiceIntentCandidate: Codable, Hashable, Identifiable {
    var supplement_id: String
    var name: String
    var intake_dose: String? = nil

    var id: String { supplement_id }
}

/// One food the utterance named. `nutrients` nil = NOT FOUND in the catalog.
struct VoiceFoodItem: Codable, Hashable {
    var name: String
    @DefaultEmptyString var raw_text: String = ""
    var quantity: Double? = nil
    var serving_unit: String? = nil
    var nutrients: [String: Double?]? = nil
    var confidence: Double? = nil
    var matched_catalog_id: String? = nil
}

/// One PROPOSED action. `kind` ∈ supplement | measurement | water | sleep | dose | journal |
/// symptom | food | exercise | unknown.
struct VoiceAction: Codable, Hashable {
    var kind: String
    var confidence: Double
    var summary: String
    var member_id: String
    var member_name: String
    // Set only on kind = unknown: negated | question | generic | unavailable.
    var reason: String? = nil
    // When it happened (ISO, aware). nil = now. Sleep uses night_of instead.
    var occurred_at: String? = nil
    var supplement_id: String? = nil
    var supplement_name: String? = nil
    var intake_dose: String? = nil
    var spoken_count: Int? = nil
    // Ambiguous supplement match → the user picks.
    @DefaultEmptyList var candidates: [VoiceIntentCandidate] = []
    var metric_type: String? = nil
    var custom_metric: String? = nil
    var value: Double? = nil
    var value2: Double? = nil
    var unit: String? = nil
    var duration_min: Int? = nil
    var night_of: String? = nil // YYYY-MM-DD (sleep)
    var dose_kind: String? = nil
    var dose_name: String? = nil
    var dose_amount: Double? = nil
    var dose_unit: String? = nil
    var mood: Int? = nil // 1–5, the journal's scale
    @DefaultEmptyList var journal_tags: [String] = []
    var journal_text: String? = nil
    var symptom_kind: String? = nil // the episode vocabulary (EPISODE_KINDS)
    var severity: Int? = nil // 0–10
    var ongoing: Bool? = nil
    var meal: String? = nil // breakfast | lunch | dinner | snack
    @DefaultEmptyList var food_items: [VoiceFoodItem] = []
    var activity_type: String? = nil // the workout vocabulary (activityLabelW)
    var distance_m: Double? = nil
}

/// A parsed (not yet applied) utterance: every proposed action in `actions`, in spoken order.
/// The top-level action fields mirror `actions[0]` (for older app builds).
struct VoiceIntentOut: Codable, Hashable {
    var kind: String
    var confidence: Double
    // The hypothesis the actions were parsed from — may be one of the alternatives.
    var transcript: String
    var member_id: String
    var member_name: String
    var summary: String
    var tier: String? = nil
    var reason: String? = nil
    var occurred_at: String? = nil
    var supplement_id: String? = nil
    var supplement_name: String? = nil
    var intake_dose: String? = nil
    var spoken_count: Int? = nil
    @DefaultEmptyList var candidates: [VoiceIntentCandidate] = []
    var metric_type: String? = nil
    var custom_metric: String? = nil
    var value: Double? = nil
    var value2: Double? = nil
    var unit: String? = nil
    var duration_min: Int? = nil
    var night_of: String? = nil // YYYY-MM-DD (sleep)
    var dose_kind: String? = nil
    var dose_name: String? = nil
    var dose_amount: Double? = nil
    var dose_unit: String? = nil
    var mood: Int? = nil
    @DefaultEmptyList var journal_tags: [String] = []
    var journal_text: String? = nil
    var symptom_kind: String? = nil
    var severity: Int? = nil
    var ongoing: Bool? = nil
    var meal: String? = nil
    @DefaultEmptyList var food_items: [VoiceFoodItem] = []
    var activity_type: String? = nil
    var distance_m: Double? = nil
    @DefaultEmptyList var actions: [VoiceAction] = []
}

/// A confirmed food line. `nutrients` is REQUIRED and carries only known values — the server
/// re-validates it through `Nutrients`, whose fields reject null.
struct VoiceFoodItemIn: Codable, Hashable {
    var name: String
    var quantity: Double = 1
    var serving_unit: String? = nil
    var nutrients: [String: Double]
    var confidence: Double? = nil
}

struct VoiceApplyRequest: Codable, Hashable {
    var kind: String
    var member_id: String
    var supplement_id: String? = nil
    var supplement_name: String? = nil
    var intake_dose: String? = nil
    var metric_type: String? = nil
    var custom_metric: String? = nil
    var value: Double? = nil
    var value2: Double? = nil
    var unit: String? = nil
    var duration_min: Int? = nil
    var night_of: String? = nil
    var dose_kind: String? = nil
    var dose_name: String? = nil
    var dose_amount: Double? = nil
    var dose_unit: String? = nil
    var taken_on: String? = nil
    var notes: String? = nil
    // When it happened (ISO instant). nil = now; the server 422s the future and > 30 days back.
    var occurred_at: String? = nil
    // The zone a food/journal/workout's calendar day is taken in — the same zone as the parse.
    var tz: String? = nil
    var mood: Int? = nil
    var journal_tags: [String]? = nil
    var journal_text: String? = nil
    // A dictated note for the author's private journal, sealed on the device with the journal key
    // (`VoiceApplyRequest.sealedJournal`); `journal_text` is then left out.
    // TWIN: Android data/ApiModels.kt ↔ web lib/api.ts sealVoiceJournalAction.
    var encrypted_text: String? = nil
    // The sealed text replaces the day's prose, so this names the entry it was built on.
    var journal_expected_updated_at: String? = nil
    var symptom_kind: String? = nil
    var severity: Int? = nil
    var ongoing: Bool? = nil
    var meal: String? = nil
    var food_items: [VoiceFoodItemIn]? = nil
    var activity_type: String? = nil
    var distance_m: Double? = nil
}

struct VoiceApplyOut: Codable, Hashable {
    var kind: String
    var summary: String
    // The realtime resource the write changed — also which DELETE undoes it.
    var resource: String
    var created_id: String? = nil
    // Every row this action created; EMPTY for a journal merge (not undoable).
    @DefaultEmptyList var created_ids: [String] = []
}

/// Several confirmed actions, written in ONE transaction (all or nothing).
struct VoiceApplyBatch: Codable, Hashable {
    var actions: [VoiceApplyRequest]
}

struct VoiceApplyBatchOut: Codable, Hashable {
    @DefaultEmptyList var results: [VoiceApplyOut] = []
    // True when this Idempotency-Key was already applied: nothing was written again and
    // `results` is empty — the client treats it as the success it already was.
    @DefaultFalse var idempotent_replay: Bool = false
}
