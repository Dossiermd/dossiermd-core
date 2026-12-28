package com.dossiermd.data

import okhttp3.MultipartBody
import okhttp3.RequestBody
import okhttp3.ResponseBody
import retrofit2.http.Body
import retrofit2.http.DELETE
import retrofit2.http.GET
import retrofit2.http.HTTP
import retrofit2.http.Header
import retrofit2.http.Multipart
import retrofit2.http.PATCH
import retrofit2.http.POST
import retrofit2.http.PUT
import retrofit2.http.Part
import retrofit2.http.Path
import retrofit2.http.Query
import retrofit2.http.QueryMap
import retrofit2.http.Streaming

/** Retrofit interface for the DossierMD API. Paths are relative to the base URL
 *  (which ends in `/`). Auth header is added by [AuthInterceptor]. */
interface ApiService {
    @GET("families/{fid}/record-explanations/capability")
    suspend fun explanationCapability(@Path("fid") familyId: String): CapabilityOut
    @GET("families/{fid}/record-explanations/sources/{kind}/{id}")
    suspend fun explanationSource(@Path("fid") familyId: String, @Path("kind") kind: String, @Path("id") id: String): SourcePreviewOut
    @POST("families/{fid}/record-explanations")
    suspend fun createExplanation(@Path("fid") familyId: String, @Body body: ExplanationCreate): ExplanationOut
    @GET("families/{fid}/record-explanations/{id}")
    suspend fun explanation(@Path("fid") familyId: String, @Path("id") id: String): ExplanationOut
    @DELETE("families/{fid}/record-explanations/{id}")
    suspend fun deleteExplanation(@Path("fid") familyId: String, @Path("id") id: String)
    @PUT("families/{fid}/record-explanations/{id}/saved-questions")
    suspend fun saveExplanationQuestions(@Path("fid") familyId: String, @Path("id") id: String, @Body body: SavedQuestionsUpdate): ExplanationOut
    @GET("families/{fid}/record-explanations/saved-questions")
    suspend fun savedExplanationQuestions(@Path("fid") familyId: String, @Query("member_id") memberId: String, @Query("cursor") cursor: String? = null): SavedQuestionsPage
    @GET("families/{fid}/record-explanations/cache-status")
    suspend fun explanationCacheStatus(@Path("fid") familyId: String, @Query("ids") ids: List<String>): List<CacheStatusOut>

    @POST("auth/login")
    suspend fun login(@Body body: LoginRequest): LoginResult

    @GET("auth/vault-epoch")
    suspend fun vaultEpoch(): VaultEpochOut

    /** The minimum supported client versions (ADR-0062). Public: sent with no Authorization
     *  header, and never refused by the floor itself. TWIN: web api.ts `clientPolicy`. */
    @GET("client-policy")
    suspend fun clientPolicy(): ClientPolicyOut

    /** The live account-creation policy: the statements a new account holder confirms and the
     *  versions they are given against. Public. TWIN: web api.ts `accountPolicy`. */
    @GET("auth/account-policy")
    suspend fun accountPolicy(): AccountPolicyOut

    @POST("auth/opaque/register/start")
    suspend fun opaqueRegisterStart(@Body body: OpaqueRegisterStartIn): OpaqueRegisterStartOut

    @POST("auth/opaque/register/finish")
    suspend fun opaqueRegisterFinish(@Body body: OpaqueRegisterFinishIn): TokenPair

    /** A fresh code for a pending sign-up; always the same answer. TWIN: web api.ts `resendSignup`. */
    @POST("auth/register/resend")
    suspend fun resendSignup(@Body body: ResendSignupRequest): VerificationSentOut

    @POST("auth/opaque/login/start")
    suspend fun opaqueLoginStart(@Body body: OpaqueLoginStartIn): OpaqueLoginStartOut

    @POST("auth/opaque/login/finish")
    suspend fun opaqueLoginFinish(@Body body: OpaqueLoginFinishIn): LoginResult

    @GET("auth/vault-keys")
    suspend fun vaultKeys(): VaultKeysOut

    /** One proof of the current password for ONE sensitive request; with `blinded_element` (an
     *  email change) also the next credential version's evaluation. Signed in. */
    @POST("auth/opaque/reauth/start")
    suspend fun opaqueReauthStart(@Body body: OpaqueProofStartIn): OpaqueProofStartOut

    /** Settle a proof used only on this device: the start charged one attempt, this clears it. */
    @POST("auth/opaque/reauth/finish")
    suspend fun opaqueReauthFinish(@Body body: OpaqueLoginFinishIn): retrofit2.Response<Unit>

    @GET("units/{familyId}/member-keys/public")
    suspend fun memberPublicKeys(@Path("familyId") familyId: String): List<MemberPublicKeyOut>

    @GET("families/{familyId}/key-change")
    suspend fun familyKeyChange(@Path("familyId") familyId: String): FamilyKeyChangeOut

    /** [grant] carries ALL of the family's current keys: a retry would find the proof spent. */
    @POST("families/{familyId}/key-change")
    suspend fun requestFamilyKeyChange(
        @Path("familyId") familyId: String,
        @Header("X-Vault-Grant") grant: String,
        @Body body: FamilyKeyChangeIn,
    ): FamilyKeyChangeOut

    @POST("auth/opaque/change-password/start")
    suspend fun opaqueChangePasswordStart(@Body body: OpaqueChangePasswordStartIn): OpaqueChangePasswordStartOut

    /** The replacement session; every other session ends. */
    @POST("auth/opaque/change-password/finish")
    suspend fun opaqueChangePasswordFinish(@Body body: OpaqueChangePasswordFinishIn): retrofit2.Response<TokenPair>

    @POST("auth/strict-tno")
    suspend fun setStrictTno(@Body body: StrictTnoIn): StrictTnoOut

    @POST("auth/recovery-escrow/start")
    suspend fun recoveryEscrowStart(@Body body: RecoveryEscrowStartIn): RecoveryEscrowStartOut

    @POST("auth/recovery-escrow/release")
    suspend fun recoveryEscrowRelease(@Body body: RecoveryEscrowReleaseIn): RecoveryEscrowReleaseOut

    // Used to finish a released 72-hour recovery (`recovery_grant`); never carries a password.
    @POST("auth/opaque/reset/start")
    suspend fun opaqueResetStart(@Body body: OpaqueResetStartIn): OpaqueResetStartOut

    @POST("auth/opaque/reset/finish")
    suspend fun opaqueResetFinish(@Body body: OpaqueResetFinishIn): OpaqueResetOut

    @POST("auth/signin-link/request")
    suspend fun requestSigninLink(@Body body: SigninLinkRequest)

    @POST("auth/signin-link/exchange")
    suspend fun exchangeSigninLink(@Body body: SigninLinkExchangeRequest): AttemptGrantOut

    @POST("auth/refresh")
    suspend fun refresh(@Body body: NativeRefreshRequest): TokenPair

    /** Mint a one-use opaque ticket for the SSE stream (keeps the access token out
     *  of the ?ticket= query string / proxy logs). Authenticated via the bearer interceptor. */
    @POST("events/ticket")
    suspend fun eventTicket(): SseTicket

    @GET("auth/2fa/status")
    suspend fun twofaStatus(): TwoFAStatus

    @POST("auth/2fa/setup")
    suspend fun twofaSetup(@Body body: TwoFASetupRequest): TwoFASetupResponse

    @POST("auth/2fa/enable")
    suspend fun twofaEnable(@Body body: TwoFAEnableRequest): TwoFAEnableResponse

    @POST("auth/2fa/recovery/acknowledge")
    suspend fun twofaAcknowledge(@Body body: TwoFARecoveryAcknowledgeRequest)

    @POST("auth/2fa/disable")
    suspend fun twofaDisable(@Body body: TwoFACodeRequest): retrofit2.Response<TwoFADisableResponse>

    @POST("auth/2fa/verify")
    suspend fun twofaVerify(@Body body: TwoFAVerifyRequest): TokenPair

    @GET("auth/passkeys")
    suspend fun listPasskeys(): List<PasskeyOut>

    /** The creation options (WebAuthn JSON) for [com.dossiermd.data.StepUpPasskeys.create]. */
    @POST("auth/passkeys/register/begin")
    suspend fun passkeyRegisterBegin(@Body body: PasskeyRegisterBeginRequest): com.google.gson.JsonObject

    @POST("auth/passkeys/register/complete")
    suspend fun passkeyRegisterComplete(@Body body: PasskeyRegisterCompleteRequest): PasskeyOut

    @HTTP(method = "DELETE", path = "auth/passkeys/{id}", hasBody = true)
    suspend fun deletePasskey(@Path("id") id: String, @Body body: PasskeyRegisterBeginRequest): retrofit2.Response<Unit>

    // The passkey check a correct password asked for, on an account with no authenticator app.
    @POST("auth/passkey-factor/begin")
    suspend fun passkeyFactorBegin(@Body body: PasskeyFactorBeginRequest): PasskeyFactorOptionsOut

    @POST("auth/passkey-factor/complete")
    suspend fun passkeyFactorComplete(@Body body: PasskeyFactorCompleteRequest): TokenPair

    // The body proves it's you (password, or a passkey older than the reset).
    @HTTP(method = "DELETE", path = "auth/reset-hold", hasBody = true)
    suspend fun cancelResetHold(@Body body: ResetHoldCancelRequest)

    @GET("me/security-activity")
    suspend fun securityActivity(
        @Query("limit") limit: Int? = null,
        @Query("before") before: String? = null,
    ): List<SecurityActivityOut>

    @GET("me")
    suspend fun me(): Me

    // Replay one queued offline quick-log write verbatim (data/offline/ReplayWorker.kt). The
    // encoded path suffix is one of the four idempotent creates ("measurements", "doses",
    // "sleep-entries", "supplements/<id>/log"); the Idempotency-Key header makes a re-send
    // safe — the backend answers a replayed key with the original status and
    // {"id": …, "idempotent_replay": true}. Response<> (not a DTO) so the replay worker can
    // distinguish 2xx / 4xx / 5xx without exceptions.
    @POST("families/{familyId}/{path}")
    suspend fun replayQuickLog(
        @Path("familyId") familyId: String,
        @Path(value = "path", encoded = true) path: String,
        @Header("Idempotency-Key") idempotencyKey: String,
        @Body body: RequestBody,
    ): retrofit2.Response<ResponseBody>

    // The PUT sibling for a queued per-day upsert ("journal-entries" — PUT replaces the day, so
    // a re-send is idempotent by shape). Same header contract; data/offline/ReplayDispatch.kt
    // picks between the two on the queued entry's `method`.
    @PUT("families/{familyId}/{path}")
    suspend fun replayQuickLogPut(
        @Path("familyId") familyId: String,
        @Path(value = "path", encoded = true) path: String,
        @Header("Idempotency-Key") idempotencyKey: String,
        @Body body: RequestBody,
    ): retrofit2.Response<ResponseBody>

    @GET("families/{familyId}/members")
    suspend fun members(@Path("familyId") familyId: String): List<MemberDto>

    @GET("families/{familyId}/members/{memberId}")
    suspend fun member(
        @Path("familyId") familyId: String,
        @Path("memberId") memberId: String,
    ): MemberDto

    @GET("families/{familyId}/members/{memberId}/hereditary-risk")
    suspend fun hereditaryRisk(
        @Path("familyId") familyId: String,
        @Path("memberId") memberId: String,
    ): List<HereditaryRiskOut>

    // 404s (a normal "not computable", never an error to surface) unless all nine PhenoAge
    // markers are present and recent and the person has a birth date.
    @GET("families/{familyId}/members/{memberId}/biological-age")
    suspend fun biologicalAge(
        @Path("familyId") familyId: String,
        @Path("memberId") memberId: String,
    ): PhenoAgeOut

    // --- physician report share links (per person) ---
    @GET("families/{familyId}/members/{memberId}/report-links")
    suspend fun reportLinks(
        @Path("familyId") familyId: String,
        @Path("memberId") memberId: String,
    ): List<ReportLinkOut>

    @POST("families/{familyId}/members/{memberId}/report-links")
    suspend fun createReportLink(
        @Path("familyId") familyId: String,
        @Path("memberId") memberId: String,
        @Body body: ReportLinkCreate,
        @Header("X-Step-Up-Token") stepUpToken: String? = null,
    ): ReportLinkOut

    // A bounded, online-only review; creates nothing. Never queued or vaulted.
    @POST("families/{familyId}/members/{memberId}/report-preview")
    suspend fun previewReport(
        @Path("familyId") familyId: String,
        @Path("memberId") memberId: String,
        @Body body: ReportPreviewRequest,
    ): ReportPreviewOut

    @DELETE("families/{familyId}/report-links/{linkId}")
    suspend fun deleteReportLink(
        @Path("familyId") familyId: String,
        @Path("linkId") linkId: String,
    )

    // --- daily journal (private diary; one entry per person per day; never in reports) ---

    // --- DIY condition hubs (app/api/hubs.py). `hubId` is a UUID or a virtual
    // `r:<record>:<n>` id — Retrofit leaves ':' unencoded, so it arrives as one path segment. ---
    @GET("families/{familyId}/hub-templates")
    suspend fun hubTemplates(@Path("familyId") familyId: String): List<HubTemplateOut>

    @GET("families/{familyId}/members/{memberId}/hubs")
    suspend fun memberHubs(
        @Path("familyId") familyId: String,
        @Path("memberId") memberId: String,
    ): List<HubSummaryOut>

    @GET("families/{familyId}/hubs/{hubId}")
    suspend fun hub(
        @Path("familyId") familyId: String,
        @Path("hubId") hubId: String,
    ): HubOut

    @POST("families/{familyId}/members/{memberId}/hubs")
    suspend fun createHub(
        @Path("familyId") familyId: String,
        @Path("memberId") memberId: String,
        @Body body: HubCreate,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): HubOut

    // TWIN: iOS createHub(bodyJson:); dispatch the frozen attempt.
    @POST("families/{familyId}/members/{memberId}/hubs")
    suspend fun createHub(
        @Path("familyId") familyId: String,
        @Path("memberId") memberId: String,
        @Body body: RequestBody,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): HubOut

    @PUT("families/{familyId}/hubs/{hubId}")
    suspend fun updateHub(
        @Path("familyId") familyId: String,
        @Path("hubId") hubId: String,
        @Body body: HubUpdate,
    ): HubOut

    @DELETE("families/{familyId}/hubs/{hubId}")
    suspend fun deleteHub(
        @Path("familyId") familyId: String,
        @Path("hubId") hubId: String,
        @Query("revert") revert: Boolean = false,
    )

    @POST("families/{familyId}/hubs/{hubId}/hide")
    suspend fun hideHub(
        @Path("familyId") familyId: String,
        @Path("hubId") hubId: String,
    ): HubSummaryOut

    @POST("families/{familyId}/hubs/{hubId}/unhide")
    suspend fun unhideHub(
        @Path("familyId") familyId: String,
        @Path("hubId") hubId: String,
    ): HubSummaryOut

    @GET("families/{familyId}/members/{memberId}/hub-series")
    suspend fun hubSeries(
        @Path("familyId") familyId: String,
        @Path("memberId") memberId: String,
    ): List<HubSeriesOut>

    // A READ that uses POST only because an unsaved tile list is too long for a query string.
    @POST("families/{familyId}/members/{memberId}/hub-data")
    suspend fun hubData(
        @Path("familyId") familyId: String,
        @Path("memberId") memberId: String,
        @Body body: HubDataRequest,
    ): HubDataOut

    @GET("families/{familyId}/hubs/{hubId}/share-preview")
    suspend fun hubSharePreview(
        @Path("familyId") familyId: String,
        @Path("hubId") hubId: String,
    ): HubSharePreviewOut

    @GET("families/{familyId}/journal-entries")
    suspend fun journalEntries(
        @Path("familyId") familyId: String,
        @Query("member_id") memberId: String,
        @Query("start") start: String? = null,
        @Query("end") end: String? = null,
    ): List<JournalEntryOut>

    @PUT("families/{familyId}/journal-entries")
    suspend fun upsertJournalEntry(
        @Path("familyId") familyId: String,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
        @Body body: JournalEntryUpsert,
    ): JournalEntryOut

    // TWIN: iOS upsertJournalEntry(bodyJson:); dispatch the frozen attempt.
    @PUT("families/{familyId}/journal-entries")
    suspend fun upsertJournalEntry(
        @Path("familyId") familyId: String,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
        @Body body: RequestBody,
    ): CreateReceipt

    /** Deletes only the version named (its `updated_at`): 409 `journal_entry_conflict` when it changed. */
    @DELETE("families/{familyId}/journal-entries/{entryId}")
    suspend fun deleteJournalEntry(
        @Path("familyId") familyId: String,
        @Path("entryId") entryId: String,
        @Query("expected_updated_at") expectedUpdatedAt: String,
    )

    // Author-only: open this person's journal to the family, or close it again. Sharing
    // grants READ only.
    @PATCH("families/{familyId}/members/{memberId}/journal-visibility")
    suspend fun setJournalVisibility(
        @Path("familyId") familyId: String,
        @Path("memberId") memberId: String,
        @Body body: JournalVisibilityUpdate,
    ): JournalVisibilityOut

    // All of a person's entries, newest first, a page at a time: only ui/JournalShare.kt needs them.
    @GET("families/{familyId}/journal-entries")
    suspend fun journalPage(
        @Path("familyId") familyId: String,
        @Query("member_id") memberId: String,
        @Query("end") end: String,
        @Query("before") before: String?,
        @Query("limit") limit: Int,
    ): List<JournalEntryOut>

    @POST("families/{familyId}/members/{memberId}/journal-words")
    suspend fun saveJournalWords(
        @Path("familyId") familyId: String,
        @Path("memberId") memberId: String,
        @Body body: JournalWordsUpdate,
    ): JournalWordsOut

    // --- lifestyle: social history + weight goal (one lazily-created row per person) ---
    @GET("families/{familyId}/members/{memberId}/social-history")
    suspend fun socialHistory(
        @Path("familyId") familyId: String,
        @Path("memberId") memberId: String,
    ): SocialHistoryOut

    @PUT("families/{familyId}/members/{memberId}/social-history")
    suspend fun setSocialHistory(
        @Path("familyId") familyId: String,
        @Path("memberId") memberId: String,
        @Body body: SocialHistoryUpdate,
    ): SocialHistoryOut

    @GET("families/{familyId}/members/{memberId}/weight-goal")
    suspend fun weightGoal(
        @Path("familyId") familyId: String,
        @Path("memberId") memberId: String,
    ): WeightGoalOut?

    @PUT("families/{familyId}/members/{memberId}/weight-goal")
    suspend fun setWeightGoal(
        @Path("familyId") familyId: String,
        @Path("memberId") memberId: String,
        @Body body: WeightGoalUpdate,
    ): WeightGoalOut

    @DELETE("families/{familyId}/members/{memberId}/weight-goal")
    suspend fun deleteWeightGoal(
        @Path("familyId") familyId: String,
        @Path("memberId") memberId: String,
    )

    // --- physician report: builder feed + saved templates + email schedules ---
    @GET("families/{familyId}/members/{memberId}/report")
    suspend fun getMemberReport(
        @Path("familyId") familyId: String,
        @Path("memberId") memberId: String,
        @Query("sections") sections: String? = null,
        @Query("window_days") windowDays: Int? = null,
        @Query("tz") tz: String = com.dossiermd.ui.measurementRequestBounds().tz,
    ): ReportOut

    @GET("families/{familyId}/report-templates")
    suspend fun listReportTemplates(@Path("familyId") familyId: String): List<ReportTemplateOut>

    @POST("families/{familyId}/report-templates")
    suspend fun createReportTemplate(
        @Path("familyId") familyId: String,
        @Body body: ReportTemplateCreate,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): ReportTemplateOut

    // TWIN: iOS createReportTemplate(bodyJson:); dispatch the frozen attempt.
    @POST("families/{familyId}/report-templates")
    suspend fun createReportTemplate(
        @Path("familyId") familyId: String,
        @Body body: RequestBody,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): ReportTemplateOut

    @PATCH("families/{familyId}/report-templates/{templateId}")
    suspend fun updateReportTemplate(
        @Path("familyId") familyId: String,
        @Path("templateId") templateId: String,
        @Body body: ReportTemplateUpdate,
    ): ReportTemplateOut

    @DELETE("families/{familyId}/report-templates/{templateId}")
    suspend fun deleteReportTemplate(
        @Path("familyId") familyId: String,
        @Path("templateId") templateId: String,
    )

    @GET("families/{familyId}/report-schedules")
    suspend fun listReportSchedules(@Path("familyId") familyId: String): List<ReportScheduleOut>

    @POST("families/{familyId}/report-schedules")
    suspend fun createReportSchedule(
        @Path("familyId") familyId: String,
        @Body body: ReportScheduleCreate,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
        @Header("X-Step-Up-Token") stepUpToken: String? = null,
    ): ReportScheduleCreated

    // TWIN: iOS createReportSchedule(bodyJson:); dispatch the frozen attempt.
    @POST("families/{familyId}/report-schedules")
    suspend fun createReportSchedule(
        @Path("familyId") familyId: String,
        @Body body: RequestBody,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
        @Header("X-Step-Up-Token") stepUpToken: String? = null,
    ): ReportScheduleCreated

    @POST("families/{familyId}/report-schedules/{scheduleId}/password")
    suspend fun replaceReportSchedulePassword(
        @Path("familyId") familyId: String,
        @Path("scheduleId") scheduleId: String,
    ): ReportSchedulePasswordOut

    @PATCH("families/{familyId}/report-schedules/{scheduleId}")
    suspend fun updateReportSchedule(
        @Path("familyId") familyId: String,
        @Path("scheduleId") scheduleId: String,
        @Body body: ReportScheduleUpdate,
    ): ReportScheduleOut

    @DELETE("families/{familyId}/report-schedules/{scheduleId}")
    suspend fun deleteReportSchedule(
        @Path("familyId") familyId: String,
        @Path("scheduleId") scheduleId: String,
    )

    @Streaming
    @GET("families/{familyId}/members/{memberId}/photo")
    suspend fun memberPhoto(
        @Path("familyId") familyId: String,
        @Path("memberId") memberId: String,
    ): ResponseBody

    // Set/replace a person's profile photo (multipart image, ≤5 MB). Returns the
    // updated member (has_photo flips true), so the avatar can refresh.
    @Multipart
    @PUT("families/{familyId}/members/{memberId}/photo")
    suspend fun uploadMemberPhoto(
        @Path("familyId") familyId: String,
        @Path("memberId") memberId: String,
        @Part file: MultipartBody.Part,
    ): MemberDto

    @GET("families/{familyId}/records")
    suspend fun records(
        @Path("familyId") familyId: String,
        @Query("member_id") memberId: String? = null,
        // With limit/offset the server returns most-recent-first; else insertion order.
        @Query("limit") limit: Int? = null,
        @Query("offset") offset: Int? = null,
    ): List<RecordOut>

    // One record (record detail). Offline it reads the vaulted records snapshot.
    // Twins: web api.getRecord / iOS ApiService.record.
    @GET("families/{familyId}/records/{recordId}")
    suspend fun record(
        @Path("familyId") familyId: String,
        @Path("recordId") recordId: String,
    ): RecordOut

    // History pages: one page per call, `X-Next-Cursor` names the older one. Read through
    // `labPanelHistory` (data/HistoryPage.kt), never directly.
    @GET("families/{familyId}/lab-panels")
    suspend fun labPanels(
        @Path("familyId") familyId: String,
        @Query("member_id") memberId: String? = null,
        @Query("limit") limit: Int = HISTORY_PAGE_LIMIT,
        @Query("cursor") cursor: String? = null,
    ): retrofit2.Response<List<LabPanelOut>>

    // Common analytes + panel templates, to pre-fill the "Add lab panel" dialog.
    @GET("families/{familyId}/lab-catalog")
    suspend fun labCatalog(@Path("familyId") familyId: String): LabCatalog

    // Keyed like [createMember].
    @POST("families/{familyId}/lab-panels")
    suspend fun createLabPanel(
        @Path("familyId") familyId: String,
        @Body body: LabPanelCreate,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): LabPanelOut

    // TWIN: iOS createLabPanel(bodyJson:); dispatch the frozen attempt.
    @POST("families/{familyId}/lab-panels")
    suspend fun createLabPanel(
        @Path("familyId") familyId: String,
        @Body body: RequestBody,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): LabPanelOut

    // Correct a recorded panel. `results` REPLACES the panel's results wholesale, so the
    // editor has to send back every field of every result it loaded. Raw JSON preserves the
    // edit dialog's explicit clears; build it with ui/LabsScreen.kt LabPanelUpdate.toBody.
    @PATCH("families/{familyId}/lab-panels/{panelId}")
    suspend fun updateLabPanel(
        @Path("familyId") familyId: String,
        @Path("panelId") panelId: String,
        @Body body: RequestBody,
    ): LabPanelOut

    // --- care team directory ---
    // History page — read through data/HistoryPage.kt's collectors.
    @GET("families/{familyId}/care-providers")
    suspend fun careProviders(
        @Path("familyId") familyId: String,
        @Query("member_id") memberId: String? = null,
        @Query("limit") limit: Int = HISTORY_PAGE_LIMIT,
        @Query("cursor") cursor: String? = null,
    ): retrofit2.Response<List<CareProviderOut>>

    @POST("families/{familyId}/care-providers")
    suspend fun createCareProvider(
        @Path("familyId") familyId: String,
        @Body body: CareProviderCreate,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): CareProviderOut

    // TWIN: iOS createCareProvider(bodyJson:); dispatch the frozen attempt.
    @POST("families/{familyId}/care-providers")
    suspend fun createCareProvider(
        @Path("familyId") familyId: String,
        @Body body: RequestBody,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): CareProviderOut

    @PATCH("families/{familyId}/care-providers/{providerId}")
    suspend fun updateCareProvider(
        @Path("familyId") familyId: String,
        @Path("providerId") providerId: String,
        @Body body: CareProviderCreate,
    ): CareProviderOut

    @DELETE("families/{familyId}/care-providers/{providerId}")
    suspend fun deleteCareProvider(
        @Path("familyId") familyId: String,
        @Path("providerId") providerId: String,
    )

    // --- insurance policies (care admin) ---
    // History page — read through data/HistoryPage.kt's collectors.
    @GET("families/{familyId}/insurance-policies")
    suspend fun insurancePolicies(
        @Path("familyId") familyId: String,
        @Query("member_id") memberId: String? = null,
        @Query("limit") limit: Int = HISTORY_PAGE_LIMIT,
        @Query("cursor") cursor: String? = null,
    ): retrofit2.Response<List<InsurancePolicyOut>>

    @POST("families/{familyId}/insurance-policies")
    suspend fun createInsurancePolicy(
        @Path("familyId") familyId: String,
        @Body body: InsurancePolicyCreate,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): InsurancePolicyOut

    // TWIN: iOS createInsurancePolicy(bodyJson:); dispatch the frozen attempt.
    @POST("families/{familyId}/insurance-policies")
    suspend fun createInsurancePolicy(
        @Path("familyId") familyId: String,
        @Body body: RequestBody,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): InsurancePolicyOut

    @PATCH("families/{familyId}/insurance-policies/{policyId}")
    suspend fun updateInsurancePolicy(
        @Path("familyId") familyId: String,
        @Path("policyId") policyId: String,
        @Body body: InsurancePolicyCreate,
    ): InsurancePolicyOut

    @DELETE("families/{familyId}/insurance-policies/{policyId}")
    suspend fun deleteInsurancePolicy(
        @Path("familyId") familyId: String,
        @Path("policyId") policyId: String,
    )

    // --- insurance claims (care admin) ---
    // History page — read through data/HistoryPage.kt's collectors.
    @GET("families/{familyId}/insurance-claims")
    suspend fun insuranceClaims(
        @Path("familyId") familyId: String,
        @Query("member_id") memberId: String? = null,
        @Query("policy_id") policyId: String? = null,
        @Query("limit") limit: Int = HISTORY_PAGE_LIMIT,
        @Query("cursor") cursor: String? = null,
    ): retrofit2.Response<List<InsuranceClaimOut>>

    @POST("families/{familyId}/insurance-claims")
    suspend fun createInsuranceClaim(
        @Path("familyId") familyId: String,
        @Body body: InsuranceClaimCreate,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): InsuranceClaimOut

    // TWIN: iOS createInsuranceClaim(bodyJson:); dispatch the frozen attempt.
    @POST("families/{familyId}/insurance-claims")
    suspend fun createInsuranceClaim(
        @Path("familyId") familyId: String,
        @Body body: RequestBody,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): InsuranceClaimOut

    @PATCH("families/{familyId}/insurance-claims/{claimId}")
    suspend fun updateInsuranceClaim(
        @Path("familyId") familyId: String,
        @Path("claimId") claimId: String,
        @Body body: InsuranceClaimUpdate,
    ): InsuranceClaimOut

    @DELETE("families/{familyId}/insurance-claims/{claimId}")
    suspend fun deleteInsuranceClaim(
        @Path("familyId") familyId: String,
        @Path("claimId") claimId: String,
    )

    // --- out-of-pocket medical expenses (care admin) ---
    // History page — read through data/HistoryPage.kt's collectors.
    @GET("families/{familyId}/medical-expenses")
    suspend fun medicalExpenses(
        @Path("familyId") familyId: String,
        @Query("member_id") memberId: String? = null,
        @Query("policy_id") policyId: String? = null,
        @Query("limit") limit: Int = HISTORY_PAGE_LIMIT,
        @Query("cursor") cursor: String? = null,
    ): retrofit2.Response<List<MedicalExpenseOut>>

    @POST("families/{familyId}/medical-expenses")
    suspend fun createMedicalExpense(
        @Path("familyId") familyId: String,
        @Body body: MedicalExpenseCreate,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): MedicalExpenseOut

    // TWIN: iOS createMedicalExpense(bodyJson:); dispatch the frozen attempt.
    @POST("families/{familyId}/medical-expenses")
    suspend fun createMedicalExpense(
        @Path("familyId") familyId: String,
        @Body body: RequestBody,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): MedicalExpenseOut

    @PATCH("families/{familyId}/medical-expenses/{expenseId}")
    suspend fun updateMedicalExpense(
        @Path("familyId") familyId: String,
        @Path("expenseId") expenseId: String,
        @Body body: MedicalExpenseUpdate,
    ): MedicalExpenseOut

    @DELETE("families/{familyId}/medical-expenses/{expenseId}")
    suspend fun deleteMedicalExpense(
        @Path("familyId") familyId: String,
        @Path("expenseId") expenseId: String,
    )

    // --- structured genetics (variant records) ---
    // History page — read through data/HistoryPage.kt's collectors.
    @GET("families/{familyId}/genetic-variants")
    suspend fun geneticVariants(
        @Path("familyId") familyId: String,
        @Query("member_id") memberId: String? = null,
        @Query("limit") limit: Int = HISTORY_PAGE_LIMIT,
        @Query("cursor") cursor: String? = null,
    ): retrofit2.Response<List<GeneticVariantOut>>

    @POST("families/{familyId}/genetic-variants")
    suspend fun createGeneticVariant(
        @Path("familyId") familyId: String,
        @Body body: GeneticVariantCreate,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): GeneticVariantOut

    // TWIN: iOS createGeneticVariant(bodyJson:); dispatch the frozen attempt.
    @POST("families/{familyId}/genetic-variants")
    suspend fun createGeneticVariant(
        @Path("familyId") familyId: String,
        @Body body: RequestBody,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): GeneticVariantOut

    @PATCH("families/{familyId}/genetic-variants/{variantId}")
    suspend fun updateGeneticVariant(
        @Path("familyId") familyId: String,
        @Path("variantId") variantId: String,
        @Body body: GeneticVariantCreate,
    ): GeneticVariantOut

    @DELETE("families/{familyId}/genetic-variants/{variantId}")
    suspend fun deleteGeneticVariant(
        @Path("familyId") familyId: String,
        @Path("variantId") variantId: String,
    )

    // --- treatment cycles (chemo / biologics / infusions) ---
    @GET("families/{familyId}/treatment-cycles")
    suspend fun treatmentCycles(
        @Path("familyId") familyId: String,
        @Query("member_id") memberId: String? = null,
    ): List<TreatmentCycleOut>

    // Keyed like [createMember].
    @POST("families/{familyId}/treatment-cycles")
    suspend fun createTreatmentCycle(
        @Path("familyId") familyId: String,
        @Body body: TreatmentCycleCreate,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): TreatmentCycleOut

    // TWIN: iOS createTreatmentCycle(bodyJson:); dispatch the frozen attempt.
    @POST("families/{familyId}/treatment-cycles")
    suspend fun createTreatmentCycle(
        @Path("familyId") familyId: String,
        @Body body: RequestBody,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): TreatmentCycleOut

    @PATCH("families/{familyId}/treatment-cycles/{cycleId}")
    suspend fun updateTreatmentCycle(
        @Path("familyId") familyId: String,
        @Path("cycleId") cycleId: String,
        @Body body: TreatmentCycleCreate,
    ): TreatmentCycleOut

    @DELETE("families/{familyId}/treatment-cycles/{cycleId}")
    suspend fun deleteTreatmentCycle(
        @Path("familyId") familyId: String,
        @Path("cycleId") cycleId: String,
    )

    // Infusion reminders are armed/disarmed SERVER-side: the anchor maths (which cycle is
    // next), the one-series-per-cycle rule and the cancel-on-stop rule live in the backend so
    // the three clients can't drift on when a chemo patient is told to turn up. This client
    // used to compose the POST /events body itself.
    @POST("families/{familyId}/treatment-cycles/{cycleId}/reminders")
    suspend fun armTreatmentReminders(
        @Path("familyId") familyId: String,
        @Path("cycleId") cycleId: String,
    ): TreatmentCycleOut

    @DELETE("families/{familyId}/treatment-cycles/{cycleId}/reminders")
    suspend fun disarmTreatmentReminders(
        @Path("familyId") familyId: String,
        @Path("cycleId") cycleId: String,
    )

    // --- newborn care log ---
    // History page — read through `newbornLogHistory` (data/HistoryPage.kt).
    @GET("families/{familyId}/newborn-logs")
    suspend fun newbornLogs(
        @Path("familyId") familyId: String,
        @Query("member_id") memberId: String? = null,
        @Query("start") start: String? = null,
        @Query("end") end: String? = null,
        @Query("limit") limit: Int = HISTORY_PAGE_LIMIT,
        @Query("cursor") cursor: String? = null,
    ): retrofit2.Response<List<NewbornLogOut>>

    @POST("families/{familyId}/newborn-logs")
    suspend fun createNewbornLog(
        @Path("familyId") familyId: String,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
        @Body body: NewbornLogCreate,
    ): NewbornLogOut

    // TWIN: iOS createNewbornLog(bodyJson:); dispatch the frozen attempt.
    @POST("families/{familyId}/newborn-logs")
    suspend fun createNewbornLog(
        @Path("familyId") familyId: String,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
        @Body body: RequestBody,
    ): CreateReceipt

    @PATCH("families/{familyId}/newborn-logs/{logId}")
    suspend fun updateNewbornLog(
        @Path("familyId") familyId: String,
        @Path("logId") logId: String,
        @Body body: NewbornLogUpdate,
    ): NewbornLogOut

    @DELETE("families/{familyId}/newborn-logs/{logId}")
    suspend fun deleteNewbornLog(
        @Path("familyId") familyId: String,
        @Path("logId") logId: String,
    )

    // --- data quality (Tier-0 only) ---
    @GET("families/{familyId}/data-quality")
    suspend fun dataQuality(@Path("familyId") familyId: String): DataQualityOut

    // --- episode / flare diary ---
    @GET("families/{familyId}/episodes")
    suspend fun episodes(
        @Path("familyId") familyId: String,
        @Query("member_id") memberId: String? = null,
        // Optional window (ISO datetimes); the history is paged — read through
        // `episodeHistory` (data/HistoryPage.kt).
        @Query("start") start: String? = null,
        @Query("end") end: String? = null,
        @Query("limit") limit: Int = HISTORY_PAGE_LIMIT,
        @Query("cursor") cursor: String? = null,
    ): retrofit2.Response<List<EpisodeOut>>

    @POST("families/{familyId}/episodes")
    suspend fun createEpisode(
        @Path("familyId") familyId: String,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
        @Body body: EpisodeCreate,
    ): EpisodeOut

    // TWIN: iOS createEpisode(bodyJson:); dispatch the frozen attempt.
    @POST("families/{familyId}/episodes")
    suspend fun createEpisode(
        @Path("familyId") familyId: String,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
        @Body body: RequestBody,
    ): CreateReceipt

    @PATCH("families/{familyId}/episodes/{episodeId}")
    suspend fun updateEpisode(
        @Path("familyId") familyId: String,
        @Path("episodeId") episodeId: String,
        @Body body: EpisodeUpdate,
    ): EpisodeOut

    @DELETE("families/{familyId}/episodes/{episodeId}")
    suspend fun deleteEpisode(
        @Path("familyId") familyId: String,
        @Path("episodeId") episodeId: String,
    )

    @DELETE("families/{familyId}/lab-panels/{panelId}")
    suspend fun deleteLabPanel(
        @Path("familyId") familyId: String,
        @Path("panelId") panelId: String,
    )

    // One analyte's values over time (across panels), for the trend chart.
    // Pages go to OLDER results, each ascending within the page — read through `analyteTrendHistory`.
    @GET("families/{familyId}/lab-results")
    suspend fun analyteTrend(
        @Path("familyId") familyId: String,
        @Query("member_id") memberId: String,
        @Query("analyte") analyte: String,
        @Query("limit") limit: Int = HISTORY_PAGE_LIMIT,
        @Query("cursor") cursor: String? = null,
    ): retrofit2.Response<List<LabTrendPoint>>

    @GET("families/{familyId}/documents")
    suspend fun documents(
        @Path("familyId") familyId: String,
        @Query("member_id") memberId: String? = null,
        @Query("document_type") documentType: String? = null,
        @Query("year") year: Int? = null,
        @Query("ungrouped") ungrouped: Boolean? = null,
        @Query("sort") sort: String? = null,
        @Query("sort_by") sortBy: String? = null, // "document_date" | "uploaded"
        @Query("limit") limit: Int? = null,
        @Query("offset") offset: Int? = null,
    ): List<DocumentOut>

    @PATCH("families/{familyId}/documents/{documentId}")
    suspend fun updateDocument(
        @Path("familyId") familyId: String,
        @Path("documentId") documentId: String,
        @Body body: DocumentUpdate,
    ): DocumentOut

    @GET("families/{familyId}/collections")
    suspend fun collections(
        @Path("familyId") familyId: String,
        @Query("member_id") memberId: String? = null,
    ): List<CollectionOut>

    @GET("families/{familyId}/collections/{collectionId}")
    suspend fun collection(
        @Path("familyId") familyId: String,
        @Path("collectionId") collectionId: String,
    ): CollectionDetailOut

    @GET("families/{familyId}/documents/{documentId}")
    suspend fun document(
        @Path("familyId") familyId: String,
        @Path("documentId") documentId: String,
    ): DocumentOut

    @DELETE("families/{familyId}/documents/{documentId}")
    suspend fun deleteDocument(
        @Path("familyId") familyId: String,
        @Path("documentId") documentId: String,
    )

    @Streaming
    @GET("families/{familyId}/documents/{documentId}/content")
    suspend fun documentContent(
        @Path("familyId") familyId: String,
        @Path("documentId") documentId: String,
    ): ResponseBody

    /** The bytes a share link may carry: a photo without its location and camera details. */
    @Streaming
    @GET("families/{familyId}/documents/{documentId}/content?for_sharing=true")
    suspend fun documentContentForSharing(
        @Path("familyId") familyId: String,
        @Path("documentId") documentId: String,
    ): ResponseBody

    // Keyed like [createMember]: a retried upload after a lost response would otherwise store (and
    // OCR) the same file twice. A header, never a form part.
    @Multipart
    @POST("families/{familyId}/documents")
    suspend fun uploadDocument(
        @Path("familyId") familyId: String,
        @Part("member_id") memberId: RequestBody,
        @Part("document_type") documentType: RequestBody,
        @Part("document_date") documentDate: RequestBody?,
        @Part("password") password: RequestBody?,
        @Part file: MultipartBody.Part,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
        // Optional friendly name; the server applies it only to a single stored document.
        @Part("display_name") displayName: RequestBody? = null,
    ): List<DocumentOut>

    // Upload a folder/zip of files as one collection ("study"). Many file parts OR
    // a single .zip (unpacked server-side into the same collection).
    @Multipart
    @POST("families/{familyId}/collections")
    suspend fun uploadCollection(
        @Path("familyId") familyId: String,
        @Part("member_id") memberId: RequestBody,
        @Part("name") name: RequestBody,
        @Part("document_type") documentType: RequestBody,
        @Part("collection_date") collectionDate: RequestBody?,
        @Part files: List<MultipartBody.Part>,
        // A retried study after a lost answer replays the stored collection.
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): CollectionDetailOut

    @GET("families/{familyId}/measurements")
    suspend fun measurements(
        @Path("familyId") familyId: String,
        @Query("member_id") memberId: String? = null,
        @Query("metric_type") metricType: String? = null,
        // Optional time window (ISO datetimes) — e.g. one day at full resolution.
        // NB: with no start/end/limit the server now DEFAULTS to the last 90 days; pass an
        // explicit far-past `start` (e.g. "1900-01-01T00:00:00Z") for an all-time series.
        @Query("start") start: String? = null,
        @Query("end") end: String? = null,
        // Cap DB rows to the most-recent N; compose with `offset` for newest-first paging.
        @Query("limit") limit: Int? = null,
        @Query("offset") offset: Int? = null,
        // Downsample each metric series to ~this many points (LTTB) so long histories
        // scale; null = full resolution.
        @Query("max_points") maxPoints: Int? = null,
        // Narrow to ONE custom series (metric_type "other"), so `limit` means the newest N of
        // that series rather than of every custom series the person logs — pass it whenever the
        // active series is `other:<name>`. Last, so positional callers are unaffected.
        @Query("custom_metric") customMetric: String? = null,
        @Query("tz") tz: String = com.dossiermd.ui.measurementRequestBounds().tz,
    ): List<MeasurementOut>

    // One person's series over the last 90 days without reading a dense one in full: every reading
    // when there are at most 1,000, else each series' first and newest ones.
    @GET("families/{familyId}/measurements/index")
    suspend fun measurementIndex(
        @Path("familyId") familyId: String,
        @Query("member_id") memberId: String,
    ): MeasurementIndexOut

    // Per-BUCKET rollup aggregates + the coverage envelope — one point per bucket per series, no
    // raw-row decrypt (wide chart windows). `grain` is "day" or "hour" and is picked by the CALL
    // SITE from the visible span (ui/Rollup.kt `grainForSpan`), never by the endpoint. With no
    // start/end the server defaults to the last 5 years; a span beyond ~10 years is a 422.
    @GET("families/{familyId}/measurements/daily")
    suspend fun measurementsDaily(
        @Path("familyId") familyId: String,
        @Query("member_id") memberId: String? = null,
        @Query("metric_type") metricType: String? = null,
        @Query("custom_metric") customMetric: String? = null,
        @Query("grain") grain: String? = null,
        @Query("start") start: String? = null,
        @Query("end") end: String? = null,
        @Query("limit") limit: Int? = null,
    ): MeasurementDailyResponse

    // Exact per-series statistics over a window — NEVER decimated (it reads every reading in
    // start..end), so its `n` is the true count behind a max_points-sampled raw chart.
    // The client reads only `n` (see SeriesSummaryOut). Twin: iOS ApiService.measurementsSummary.
    @GET("families/{familyId}/measurements/summary")
    suspend fun measurementsSummary(
        @Path("familyId") familyId: String,
        @Query("member_id") memberId: String? = null,
        @Query("metric_type") metricType: String? = null,
        @Query("custom_metric") customMetric: String? = null,
        @Query("start") start: String? = null,
        @Query("end") end: String? = null,
        @Query("bands") bands: String? = null,
        @Query("threshold_unit") threshold_unit: String? = null,
        @Query("tz") tz: String = com.dossiermd.ui.measurementRequestBounds().tz,
        // Both options belong to every request and cache identity. Twin: iOS histBins/agpSlots.
        @Query("hist_bins") histBins: Int = 12,
        @Query("agp_slots") agpSlots: Int = 0,
    ): List<SeriesSummaryOut>

    // Delete all of a member's readings from one source (e.g. "health_app") — for a clean
    // re-import after the de-duplicated Health Connect sync fix.
    @DELETE("families/{familyId}/measurements")
    suspend fun deleteMeasurementsBySource(
        @Path("familyId") familyId: String,
        @Query("member_id") memberId: String,
        @Query("source") source: String,
        // Scope the wipe to ONE registered source (the Health Connect connection) so a re-import
        // of synced data never also deletes FILE imports (which share source='health_app').
        @Query("source_id") sourceId: String? = null,
    )

    @GET("families/{familyId}/health-sources")
    suspend fun healthSources(
        @Path("familyId") familyId: String,
        @Query("member_id") memberId: String? = null,
    ): List<HealthSourceOut>

    @POST("families/{familyId}/health-sources")
    suspend fun registerHealthSource(
        @Path("familyId") familyId: String,
        @Body body: HealthSourceCreate,
    ): HealthSourceOut

    @DELETE("families/{familyId}/health-sources/{sourceId}")
    suspend fun deleteHealthSource(
        @Path("familyId") familyId: String,
        @Path("sourceId") sourceId: String,
    )

    /** [backgroundWrite]: [Network.BACKGROUND_WRITE_VALUE] from the device-sync uploaders (Health
     *  Connect, CGM, screen time, the glucose broadcast). It marks the upload write-only: no
     *  `X-Vault-Grant` is sealed for it, and the marker is sent, because the server takes a
     *  keyless batch only when it reads it. Left null, the batch is an ordinary write and carries
     *  keys; the route is not keyless by its path. */
    @POST("families/{familyId}/measurements/batch")
    suspend fun batch(
        @Path("familyId") familyId: String,
        @Body body: MeasurementBatch,
        @Header(Network.BACKGROUND_WRITE_HEADER) backgroundWrite: String? = null,
    ): List<MeasurementOut>

    @GET("measurement-reference")
    suspend fun measurementReference(): MeasurementReferenceOut

    /** The phone sync's batch: same route, counted receipt (with cloud precedence). */
    @POST("families/{familyId}/measurements/batch?report_skipped_cloud=true")
    suspend fun batchDevice(
        @Path("familyId") familyId: String,
        @Body body: MeasurementBatch,
        @Header(Network.BACKGROUND_WRITE_HEADER) backgroundWrite: String? = null,
    ): MeasurementBatchOut

    @POST("families/{familyId}/measurements/batch?report_rejections=true")
    suspend fun batchWithRejections(
        @Path("familyId") familyId: String,
        @Body body: MeasurementBatch,
    ): MeasurementBatchOut

    @Multipart
    @POST("families/{familyId}/measurements/import")
    suspend fun importMeasurements(
        @Path("familyId") familyId: String,
        @Part("member_id") memberId: RequestBody,
        @Part("fmt") fmt: RequestBody,
        @Part file: MultipartBody.Part,
    ): MeasurementImportResult

    // Two-phase file import. Preview parses + stages and writes NO measurements; commit writes
    // the staged samples. `format` is optional — omitted lets the server sniff the file (there
    // is deliberately no client-side detection twin).
    @Multipart
    @POST("families/{familyId}/measurements/import/preview")
    suspend fun previewMeasurementImport(
        @Path("familyId") familyId: String,
        @Part("member_id") memberId: RequestBody,
        @Part("format") format: RequestBody?,
        @Part file: MultipartBody.Part,
    ): ImportPreviewOut

    // No body: the run id IS the request. 409 = already committed, 410 = the staged run expired.
    @POST("families/{familyId}/measurements/import/{runId}/commit")
    suspend fun commitMeasurementImport(
        @Path("familyId") familyId: String,
        @Path("runId") runId: String,
    ): ImportRunOut

    @GET("families/{familyId}/import-runs")
    suspend fun listImportRuns(
        @Path("familyId") familyId: String,
        @Query("member_id") memberId: String? = null,
        @Query("limit") limit: Int? = null,
    ): ImportRunListOut

    @GET("families/{familyId}/events")
    suspend fun events(
        @Path("familyId") familyId: String,
        @Query("member_id") memberId: String? = null,
        // Optional window (dates). With none, the server defaults to scheduled_for >= today-366d
        // (all future events always included). Month-grid views pass the visible window.
        @Query("start") start: String? = null,
        @Query("end") end: String? = null,
        @Query("limit") limit: Int? = null,
        // The zone a reminder's time is read in when neither it nor the account names one.
        @Query("viewer_tz") viewerTz: String? = com.dossiermd.ui.displayZone().id,
    ): List<EventOut>

    @GET("families/{familyId}/notifications")
    suspend fun notifications(@Path("familyId") familyId: String): List<NotificationOut>

    // When the next timed reminder or refill alert falls due (null = none) — the reminder poller arms
    // a one-shot wake for it, on the answer's `Date` (notify/ReminderWake.kt).
    @GET("families/{familyId}/notifications/next-due")
    suspend fun nextDue(@Path("familyId") familyId: String): retrofit2.Response<NextDueOut>

    @GET("families/{familyId}/caregiver/overview")
    suspend fun caregiverOverview(@Path("familyId") familyId: String): CaregiverOverviewOut

    @GET("families/{familyId}/relationships")
    suspend fun relationships(@Path("familyId") familyId: String): List<RelationshipOut>

    // Form creates take an optional Idempotency-Key LAST, so the many
    // positional `(familyId, body)` call sites still compile. A form mints one key per instance
    // (`rememberCreateKey`, ui/WriteDialogs.kt) and re-sends it on every submit: a retry after a
    // response lost to a timeout replays the first create (the server answers with the full
    // response model) instead of filing a second person, record or supplement. Null = unkeyed.
    @POST("families/{familyId}/members")
    suspend fun createMember(
        @Path("familyId") familyId: String,
        @Body body: FamilyMemberCreate,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): MemberDto

    // TWIN: iOS createMember(bodyJson:); dispatch the frozen attempt.
    @POST("families/{familyId}/members")
    suspend fun createMember(
        @Path("familyId") familyId: String,
        @Body body: RequestBody,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): MemberDto

    /** Scoped profile update permits intentional exact-DOB clearing without global Gson nulls. */
    @PATCH("families/{familyId}/members/{memberId}")
    suspend fun updateMemberProfile(
        @Path("familyId") familyId: String,
        @Path("memberId") memberId: String,
        @Body body: okhttp3.RequestBody,
    ): MemberDto

    // Re-auth rides in a JSON body on the DELETE. Never queued offline.
    @HTTP(method = "DELETE", path = "families/{familyId}/members/{memberId}", hasBody = true)
    suspend fun deleteMember(
        @Path("familyId") familyId: String,
        @Path("memberId") memberId: String,
        @Body body: MemberDeleteRequest,
    ): retrofit2.Response<ErasureAcceptedOut?>

    // Keyed like [createMember]; a replay returns the existing edge rather than a 409.
    @POST("families/{familyId}/relationships")
    suspend fun createRelationship(
        @Path("familyId") familyId: String,
        @Body body: RelationshipCreate,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): RelationshipOut

    // TWIN: iOS createRelationship(bodyJson:); dispatch the frozen attempt.
    @POST("families/{familyId}/relationships")
    suspend fun createRelationship(
        @Path("familyId") familyId: String,
        @Body body: RequestBody,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): RelationshipOut

    @DELETE("families/{familyId}/relationships/{relationshipId}")
    suspend fun deleteRelationship(
        @Path("familyId") familyId: String,
        @Path("relationshipId") relationshipId: String,
    )

    @GET("families/{familyId}/tree")
    suspend fun tree(
        @Path("familyId") familyId: String,
        @Query("root_member_id") rootMemberId: String? = null,
    ): TreeResponse

    @GET("families/{familyId}/tree/connected")
    suspend fun connectedTree(
        @Path("familyId") familyId: String,
        @Query("max_degree") maxDegree: Int? = null,
        @Query("max_units") maxUnits: Int? = null,
    ): ConnectedTreeResponse

    // The family-history SUBJECT is explicit (wire `root_member_id`); null = the caller.
    // Twin: iOS `familyHistory(_:rootMemberId:)`, web `api.familyHistory(familyId, rootMemberId)`.
    @GET("families/{familyId}/family-history")
    suspend fun familyHistory(
        @Path("familyId") familyId: String,
        @Query("root_member_id") rootMemberId: String? = null,
    ): FamilyHistoryResponse

    // Connections live under /units/ (not /families/).
    @GET("units/{familyId}/connection-code")
    suspend fun connectionCodeStatus(@Path("familyId") familyId: String): ConnectionCodeStatus

    @POST("units/{familyId}/connection-code")
    suspend fun createConnectionCode(
        @Path("familyId") familyId: String,
        @Header("X-Step-Up-Token") stepUpToken: String? = null,
    ): ConnectionCodeIssued

    @DELETE("units/{familyId}/connection-code")
    suspend fun deleteConnectionCode(@Path("familyId") familyId: String)

    @GET("units/{familyId}/connections")
    suspend fun connections(@Path("familyId") familyId: String): List<ConnectionOut>

    @POST("units/{familyId}/connections")
    suspend fun requestConnection(
        @Path("familyId") familyId: String,
        @Body body: ConnectionCreate,
        @Header("X-Step-Up-Token") stepUpToken: String? = null,
    ): ConnectionOut

    @POST("connections/{connectionId}/accept")
    suspend fun acceptConnection(
        @Path("connectionId") connectionId: String,
        @Header("X-Step-Up-Token") stepUpToken: String? = null,
    ): ConnectionOut

    @POST("connections/{connectionId}/reject")
    suspend fun rejectConnection(@Path("connectionId") connectionId: String): ConnectionOut

    @POST("connections/{connectionId}/revoke")
    suspend fun revokeConnection(
        @Path("connectionId") connectionId: String,
        // The family whose screen this is, and the status it showed. Neither has a default: without
        // them this could act for the wrong family, or end a connection that just changed.
        @Query("family_id") familyId: String,
        @Query("expected_status") expectedStatus: String,
        // 'preserve' copies the other unit's people into your tree as managed members
        // before disconnecting; 'remove' severs cleanly. revoke_shares (either mode)
        // also drops the recipient's access to anything you shared with them.
        @Query("mode") mode: String = "remove",
        @Query("revoke_shares") revokeShares: Boolean = false,
    ): ConnectionRevokeOut

    // Member-linking across an accepted connection.
    @GET("connections/{connectionId}/links")
    suspend fun connectionLinks(@Path("connectionId") connectionId: String): List<MemberLinkOut>

    @GET("connections/{connectionId}/candidate-members")
    suspend fun candidateMembers(@Path("connectionId") connectionId: String): List<LinkCandidateOut>

    @POST("connections/{connectionId}/links")
    suspend fun proposeLink(
        @Path("connectionId") connectionId: String,
        @Body body: MemberLinkPropose,
    ): MemberLinkOut

    @POST("links/{linkId}/confirm")
    suspend fun confirmLink(@Path("linkId") linkId: String, @Body body: MemberLinkConfirm): MemberLinkOut

    @POST("links/{linkId}/remove")
    suspend fun removeLink(@Path("linkId") linkId: String): MemberLinkOut

    // --- break-glass emergency access ---
    // Owner side (/families/{fid}/…): manage standing grants + veto incoming requests.
    @GET("families/{familyId}/break-glass-grants")
    suspend fun breakGlassGrants(@Path("familyId") familyId: String): List<BreakGlassGrantOut>

    @POST("families/{familyId}/break-glass-grants")
    suspend fun createBreakGlassGrant(
        @Path("familyId") familyId: String,
        @Body body: BreakGlassGrantCreate,
        @Header("X-Step-Up-Token") stepUpToken: String? = null,
    ): BreakGlassGrantOut

    // ADR-0061: the contact family's vault public key, for a grant's emergency keys.
    @GET("families/{familyId}/break-glass-contacts/{connectionId}/key")
    suspend fun emergencyContactKey(
        @Path("familyId") familyId: String,
        @Path("connectionId") connectionId: String,
    ): EmergencyContactKeyOut

    @PATCH("families/{familyId}/break-glass-grants/{grantId}")
    suspend fun updateBreakGlassGrant(
        @Path("familyId") familyId: String,
        @Path("grantId") grantId: String,
        @Body body: BreakGlassGrantUpdate,
        @Header("X-Step-Up-Token") stepUpToken: String? = null,
    ): BreakGlassGrantOut

    @DELETE("families/{familyId}/break-glass-grants/{grantId}")
    suspend fun deleteBreakGlassGrant(
        @Path("familyId") familyId: String,
        @Path("grantId") grantId: String,
    )

    @GET("families/{familyId}/break-glass-requests")
    suspend fun breakGlassRequests(@Path("familyId") familyId: String): List<BreakGlassRequestOut>

    @POST("families/{familyId}/break-glass-requests/{requestId}/veto")
    suspend fun vetoBreakGlassRequest(
        @Path("familyId") familyId: String,
        @Path("requestId") requestId: String,
    ): BreakGlassRequestOut

    // Grantee side (/connections/{cid}/…): see what you may request, invoke it, poll the released link.
    // `family_id` is the family whose screen this is: one person can belong to both sides.
    @GET("connections/{connectionId}/break-glass-grants")
    suspend fun availableBreakGlass(
        @Path("connectionId") connectionId: String,
        @Query("family_id") familyId: String,
    ): List<BreakGlassGrantOut>

    @GET("connections/{connectionId}/break-glass")
    suspend fun breakGlassOutgoing(
        @Path("connectionId") connectionId: String,
        @Query("family_id") familyId: String,
    ): List<BreakGlassRequestOut>

    @POST("connections/{connectionId}/break-glass")
    suspend fun requestBreakGlass(
        @Path("connectionId") connectionId: String,
        @Query("family_id") familyId: String,
        @Body body: BreakGlassRequestCreate,
    ): BreakGlassRequestOut

    /** Replace a lost one-time link: same scope and expiry, and the old link stops working. */
    @POST("connections/{connectionId}/break-glass/{requestId}/reissue")
    suspend fun reissueBreakGlass(
        @Path("connectionId") connectionId: String,
        @Path("requestId") requestId: String,
        @Query("family_id") familyId: String,
        @Header("X-Step-Up-Token") stepUpToken: String? = null,
    ): BreakGlassRequestOut

    // --- device-sealed outward sharing (ADR-0061; app/api/outward.py) ---
    // prepare → seal on this device → upload → activate. Never queued offline: a share needs the
    // server now. The link key and password are never in any request; the X-Vault-Grant the auth
    // interceptor seals carries the standard key only (a private emergency copy asks for more).
    @POST("families/{familyId}/members/{memberId}/report-links/prepare")
    suspend fun prepareReportLink(
        @Path("familyId") familyId: String,
        @Path("memberId") memberId: String,
        @Body body: ReportLinkPrepare,
        @Header("X-Step-Up-Token") stepUpToken: String? = null,
    ): OutwardPrepared

    @POST("families/{familyId}/documents/{documentId}/share-links/prepare")
    suspend fun prepareDocumentLink(
        @Path("familyId") familyId: String,
        @Path("documentId") documentId: String,
        @Body body: SealedDocumentLinkPrepare,
        @Header("X-Step-Up-Token") stepUpToken: String? = null,
    ): OutwardPrepared

    @POST("families/{familyId}/collections/{collectionId}/share-links/prepare")
    suspend fun prepareCollectionLink(
        @Path("familyId") familyId: String,
        @Path("collectionId") collectionId: String,
        @Body body: SealedDocumentLinkPrepare,
        @Header("X-Step-Up-Token") stepUpToken: String? = null,
    ): OutwardPrepared

    /** The sealed envelope's bytes (`application/octet-stream`); 204. */
    @PUT("families/{familyId}/outward-blobs/{blobId}")
    suspend fun uploadOutwardBlob(
        @Path("familyId") familyId: String,
        @Path("blobId") blobId: String,
        @Body body: RequestBody,
    ): retrofit2.Response<Unit>

    @POST("families/{familyId}/report-links/{linkId}/activate")
    suspend fun activateReportLink(
        @Path("familyId") familyId: String,
        @Path("linkId") linkId: String,
        @Body body: SealedLinkActivate,
    ): SealedLinkCreated

    @POST("families/{familyId}/share-links/{linkId}/activate")
    suspend fun activateShareLink(
        @Path("familyId") familyId: String,
        @Path("linkId") linkId: String,
        @Body body: SealedLinkActivate,
    ): SealedLinkCreated

    @GET("families/{familyId}/outward/pending")
    suspend fun outwardPending(
        @Path("familyId") familyId: String,
        @Query("private_keys") privateKeys: Boolean = false,
    ): OutwardPendingOut

    @POST("families/{familyId}/report-schedules/{scheduleId}/runs/prepare")
    suspend fun prepareScheduleRun(
        @Path("familyId") familyId: String,
        @Path("scheduleId") scheduleId: String,
    ): OutwardPrepared

    @POST("families/{familyId}/report-schedules/{scheduleId}/runs/{runId}/activate")
    suspend fun activateScheduleRun(
        @Path("familyId") familyId: String,
        @Path("scheduleId") scheduleId: String,
        @Path("runId") runId: String,
    ): retrofit2.Response<Unit>

    @POST("families/{familyId}/breakglass/grants/{grantId}/snapshot/prepare")
    suspend fun prepareEmergencySnapshot(
        @Path("familyId") familyId: String,
        @Path("grantId") grantId: String,
    ): OutwardPrepared

    @POST("families/{familyId}/breakglass/grants/{grantId}/snapshot/activate")
    suspend fun activateEmergencySnapshot(
        @Path("familyId") familyId: String,
        @Path("grantId") grantId: String,
        @Body body: EmergencySnapshotActivate,
    ): retrofit2.Response<Unit>

    // Account / password.
    // Server-side sign-out of THIS device (revokes its refresh token); best-effort —
    // the client discards its local tokens regardless (DossierMDRepository.logout).
    @POST("auth/logout")
    suspend fun logout()

    // --- signed-in devices (sessions; Settings → Security "Devices") ---

    @GET("me/devices")
    suspend fun devices(): List<DeviceOut>

    @POST("me/devices/{deviceId}/revoke")
    suspend fun revokeDevice(@Path("deviceId") deviceId: String)

    // Sign out everywhere: kills every session including this one (token_version bump),
    // so the caller must clear the local session afterwards too.
    @POST("me/devices/revoke-all")
    suspend fun revokeAllDevices()

    // --- personal API keys (public developer API; Settings → Advanced → API keys) ---
    // Method names are the iOS twin's — keep them identical.

    @GET("me/api-tokens/scopes")
    suspend fun apiScopes(): List<ApiScopeOut>

    @GET("me/api-tokens")
    suspend fun apiTokens(): List<ApiTokenOut>

    @POST("me/api-tokens")
    suspend fun createApiToken(@Body body: ApiTokenCreate): ApiTokenOut

    @DELETE("me/api-tokens/{tokenId}")
    suspend fun revokeApiToken(@Path("tokenId") tokenId: String)

    @DELETE("me/api-tokens")
    suspend fun revokeAllApiTokens()

    // --- AI assistants (patient MCP connector). Method names are the iOS twin's. ---

    @GET("me/mcp")
    suspend fun mcpOverview(): McpOverviewOut

    /** Sharing step-up: callers wrap it in `runSharing` (SharingCallSitesTest). */
    @POST("me/mcp/tokens")
    suspend fun createMcpToken(
        @Body body: McpTokenCreate,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
        @Header("X-Step-Up-Token") stepUpToken: String? = null,
    ): McpTokenCreatedOut

    @DELETE("me/mcp/grants/{grantId}")
    suspend fun revokeMcpGrant(@Path("grantId") grantId: String)

    @GET("me/api-tokens/{tokenId}/usage")
    suspend fun apiTokenUsage(
        @Path("tokenId") tokenId: String,
        @Query("days") days: Int = 30,
    ): ApiUsageOut

    // Answers a fresh pair: the change bumps token_version, which kills this device's own tokens
    // too. Publish it through [DossierMDRepository.changePassword], never discard it. Response<>
    // because a server from before the pair answers 204 with no body, which a plain TokenPair turned
    // into a KotlinNullPointerException: the password HAD changed, and the dialog blamed it.
    @POST("auth/change-password")
    suspend fun changePassword(@Body body: ChangePasswordRequest): retrofit2.Response<TokenPair>

    @POST("auth/change-email")
    suspend fun changeEmail(@Body body: ChangeEmailRequest): retrofit2.Response<ChangeEmailStartOut>

    @POST("auth/email/verify")
    suspend fun startEmailVerify(): VerificationSentOut

    @POST("auth/email/confirm")
    suspend fun confirmEmail(@Body body: ConfirmEmailRequest): retrofit2.Response<Unit>

    @POST("auth/email/resend")
    suspend fun resendEmailCode(): VerificationSentOut

    @POST("auth/request-reset")
    suspend fun requestReset(@Body body: RequestResetRequest)

    // In-app feedback (→ operator console) + help-article helpfulness votes.
    @POST("feedback")
    suspend fun submitFeedback(@Body body: FeedbackCreate)

    @POST("help-votes")
    suspend fun voteHelpArticle(@Body body: HelpVoteCreate)

    // --- support tickets (→ operator console; user-scoped, not family-scoped) ---

    @GET("support/tickets")
    suspend fun supportTickets(): List<SupportTicketOut>

    @POST("support/tickets")
    suspend fun createSupportTicket(@Body body: SupportTicketCreate): SupportTicketOut

    @GET("support/tickets/{ticketId}")
    suspend fun supportTicket(@Path("ticketId") ticketId: String): SupportTicketDetailOut

    @POST("support/tickets/{ticketId}/messages")
    suspend fun replySupportTicket(
        @Path("ticketId") ticketId: String,
        @Body body: SupportMessageCreate,
    ): SupportMessageOut

    @POST("support/tickets/{ticketId}/close")
    suspend fun closeSupportTicket(@Path("ticketId") ticketId: String): SupportTicketOut

    // Retrofit treats 202 as success: Response.isSuccessful covers every 2xx response.
    // Close the account; choose to revoke or keep what was shared with relatives.
    @POST("auth/close-account")
    suspend fun closeAccount(@Body body: CloseAccountRequest): CloseAccountResponse

    @GET("auth/close-account/preview")
    suspend fun closeAccountPreview(): ClosePreviewOut

    @POST("families/{familyId}/leave")
    suspend fun leaveFamily(
        @Path("familyId") familyId: String,
        @Body body: LeaveFamilyRequest,
    ): LeaveFamilyOut

    // Whole-family erasure (crypto-shred). Owner-only, immediate and irreversible.
    @GET("families/{familyId}/erase-preview")
    suspend fun familyErasePreview(@Path("familyId") familyId: String): FamilyErasePreviewOut

    @POST("families/{familyId}/erase")
    suspend fun eraseFamily(
        @Path("familyId") familyId: String,
        @Body body: FamilyEraseRequest,
    ): FamilyEraseOut

    @GET("erasure-requests/{id}")
    suspend fun erasureRequest(@Path("id") id: String): ErasureRequestOut

    // A history page: read the answer through `historyPage()` (data/HistoryPage.kt).
    @GET("families/{familyId}/audit")
    suspend fun auditLog(
        @Path("familyId") familyId: String,
        @Query("limit") limit: Int = 100,
        @Query("cursor") cursor: String? = null,
        @Query("action") action: String? = null,
        @Query("actor") actor: String? = null, // "people" | "system"
        @Query("q") q: String? = null, // substring on action/resource/reason
        @Query("start") start: String? = null, // ISO datetime, >=
        @Query("end") end: String? = null, // ISO datetime, <=
        @Query("view") view: String? = null, // "all" | "recent_changes"; omitted = all
    ): retrofit2.Response<List<AuditEntryOut>>

    @GET("families/{familyId}/usage")
    suspend fun usage(@Path("familyId") familyId: String): UsageOut

    // Billing growth surfaces — read-only status + referral share + promo checklist.
    // Google Play posture: NO purchase flows, NO subscription prices, NO checkout links.
    // All of these 404 when the corresponding feature is disabled — callers hide on failure.
    @GET("families/{familyId}/billing")
    suspend fun billingStatus(@Path("familyId") familyId: String): BillingStatusOut

    @GET("families/{familyId}/billing/referral")
    suspend fun referralInfo(@Path("familyId") familyId: String): ReferralInfoOut

    // Idempotent: returns the existing code when one was already minted.
    @POST("families/{familyId}/billing/referral-code")
    suspend fun mintReferralCode(@Path("familyId") familyId: String): ReferralCodeOut

    @GET("families/{familyId}/billing/promo")
    suspend fun promoStatus(@Path("familyId") familyId: String): PromoStatusOut

    @PATCH("units/{familyId}")
    suspend fun updateUnit(
        @Path("familyId") familyId: String,
        @Body body: UnitUpdate,
    ): UnitDto

    // Invalidate this unit's recovery phrase and mint a fresh one (shown ONCE). Owner/admin
    // only, re-authed with the caller's current login password. Rate-limited server-side.
    @POST("units/{familyId}/recovery-phrase")
    suspend fun reissueRecoveryPhrase(
        @Path("familyId") familyId: String,
        @Body body: RecoveryReissueRequest,
    ): RecoveryReissueOut

    // Move a login member out to their own personal family. Owner/admin of the family, or the
    // member themselves. Returns the NEW family's one-time recovery phrase (shown ONCE).
    @POST("families/{familyId}/members/{memberId}/move-out")
    suspend fun moveOutMember(
        @Path("familyId") familyId: String,
        @Path("memberId") memberId: String,
        @Body body: MoveOutRequest,
    ): MoveOutResult

    // Point your login at an existing (unclaimed) person in this unit — "that one is me" —
    // and drop the empty placeholder person your account was created with. The step after
    // seeding a unit from an imported archive, offered via ClaimSelfDialog. 409
    // person_already_claimed / self_not_empty (see ClaimSelfDialog for the copy).
    @POST("families/{familyId}/members/{memberId}/claim-self")
    suspend fun claimSelf(
        @Path("familyId") familyId: String,
        @Path("memberId") memberId: String,
        @Body body: ClaimSelfRequest,
    ): MemberDto

    @POST("auth/step-up")
    suspend fun stepUp(@Body body:StepUpRequest):StepUpOut
    @POST("auth/step-up/passkey/begin")
    suspend fun stepUpPasskeyBegin(@Body body:StepUpPasskeyBeginRequest):StepUpPasskeyBeginOut
    @Streaming
    @GET("families/{familyId}/measurements/export.csv")
    suspend fun exportMeasurementsCsv(
        @Path("familyId") familyId:String,
        @QueryMap filters:Map<String,String> = emptyMap(),
        @Header("X-Step-Up-Token") stepUpToken:String?=null,
    ):retrofit2.Response<ResponseBody>
    @POST("families/{familyId}/members/{memberId}/claim-grants")
    suspend fun createClaimGrant(
        @Path("familyId") familyId: String,
        @Path("memberId") memberId: String,
        @Body body: ClaimGrantCreate,
        @Header("X-Step-Up-Token") stepUpToken: String? = null,
    ): ClaimGrantOut

    @DELETE("families/{familyId}/members/{memberId}/claim-grants")
    suspend fun revokeClaimGrants(@Path("familyId") familyId: String, @Path("memberId") memberId: String)

    // --- data portability (portable archive ZIP) ---

    // The complete, browsable, re-importable archive: structured data + raw files +
    // photos + an offline index.html viewer. Streamed so large archives don't buffer.
    @Streaming
    @GET("families/{familyId}/archive")
    suspend fun downloadArchive(
        @Path("familyId") familyId: String,
        @Header("X-Step-Up-Token") stepUpToken:String?=null,
        @Query("member_id") memberIds:List<String> = emptyList(),
    ): retrofit2.Response<ResponseBody>

    // The still-ENCRYPTED, restorable backup ZIP (dossiermd.backup.v2) — restore needs the
    // recovery phrase. Distinct from the decrypted portable archive above.
    @Streaming
    @GET("families/{familyId}/backup")
    suspend fun downloadBackup(
        @Path("familyId") familyId: String,
        @Header("X-Step-Up-Token") stepUpToken:String?=null,
    ): retrofit2.Response<ResponseBody>

    // A zero-standing-key family's recovery wrap, opened on the device to check a phrase
    // (security/RecoveryCheck.kt); null for a legacy family.
    @GET("units/{familyId}/recovery-phrase/wrap")
    suspend fun recoveryPhraseWrap(@Path("familyId") familyId: String): RecoveryWrapOut

    // A legacy family's read-only phrase check; a zero-standing-key family's runs on the device.
    @POST("units/{familyId}/recovery-phrase/verify")
    suspend fun verifyRecoveryPhrase(
        @Path("familyId") familyId: String,
        @Body body: RecoveryVerifyRequest,
    ): RecoveryVerifyResponse

    // Import (merge) a previously exported archive into this unit: a plain ZIP without the words of
    // sealed journals, from [archiveForImport]. Returns counts of
    // what landed (members/records/measurements/documents/…) plus which imported person (if
    // any) looks like the caller — see ArchiveImportResult. 409 archive_already_imported when
    // the exact same archive was already imported before; force=true overrides that guard.
    @Multipart
    @POST("families/{familyId}/archive/import")
    suspend fun importArchive(
        @Path("familyId") familyId: String,
        @Part file: MultipartBody.Part,
        @Query("force") force: Boolean = false,
    ): ArchiveImportResult

    // --- async (worker-offloaded) exports — no request timeout / OOM for big families ---
    @POST("families/{familyId}/exports")
    suspend fun requestExport(
        @Path("familyId") familyId: String,
        @Body body: ExportRequest,
        @Header("X-Step-Up-Token") stepUpToken:String?=null,
    ): ExportJobOut

    @GET("families/{familyId}/exports")
    suspend fun listExports(@Path("familyId") familyId: String): List<ExportJobOut>

    @DELETE("families/{familyId}/exports/{jobId}")
    suspend fun deleteExport(
        @Path("familyId") familyId: String,
        @Path("jobId") jobId: String,
    )

    @Streaming
    @GET("families/{familyId}/exports/{jobId}/download")
    suspend fun downloadExportJob(
        @Path("familyId") familyId: String,
        @Path("jobId") jobId: String,
        @Header("X-Step-Up-Token") stepUpToken:String?=null,
    ): retrofit2.Response<okhttp3.ResponseBody>

    // Server-side search: with a non-empty `q` the result includes matches from the
    // bulk-imported full ICD-10/SNOMED set (for the unit's preferred taxonomy) on top
    // of the curated common concepts; with no `q` only the small curated set is returned.
    // `category` scopes Condition vs Allergy.
    @GET("families/{familyId}/condition-catalog")
    suspend fun conditionCatalog(
        @Path("familyId") familyId: String,
        @Query("q") q: String? = null,
        @Query("category") category: String? = null,
    ): ConditionCatalogOut

    // --- safe writes ---

    @POST("families/{familyId}/notifications/{notificationId}/snooze")
    suspend fun snoozeNotification(
        @Path("familyId") familyId: String,
        @Path("notificationId") notificationId: String,
        @Query("minutes") minutes: Int = 60,
    ): retrofit2.Response<Unit>

    @POST("families/{familyId}/notifications/{notificationId}/read")
    suspend fun markNotificationRead(
        @Path("familyId") familyId: String,
        @Path("notificationId") notificationId: String,
    )

    @POST("families/{familyId}/measurements")
    suspend fun createMeasurement(
        @Path("familyId") familyId: String,
        // TWIN: iOS createMeasurement. Both initial send and Retry use frozen UTF-8 bytes.
        @Header("Idempotency-Key") idempotencyKey: String? = null,
        @Body body: okhttp3.RequestBody,
    ): MeasurementCreateReceipt

    // Keyed like [createMember].
    @POST("families/{familyId}/events")
    suspend fun createEvent(
        @Path("familyId") familyId: String,
        @Body body: EventCreate,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): EventOut

    // TWIN: iOS createEvent(bodyJson:); dispatch the frozen attempt.
    @POST("families/{familyId}/events")
    suspend fun createEvent(
        @Path("familyId") familyId: String,
        @Body body: RequestBody,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): EventOut

    // Keyed per event, not per status: a lost-response retry of a living reminder's resolve
    // otherwise logs a second intake and rolls the reminder forward twice.
    // A replay answers with the event as it now stands.
    @POST("families/{familyId}/events/{eventId}/resolve")
    suspend fun resolveEvent(
        @Path("familyId") familyId: String,
        @Path("eventId") eventId: String,
        @Body body: EventResolve,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): EventOut

    // TWIN: iOS resolveEvent(bodyJson:); dispatch the frozen attempt.
    @POST("families/{familyId}/events/{eventId}/resolve")
    suspend fun resolveEvent(
        @Path("familyId") familyId: String,
        @Path("eventId") eventId: String,
        @Body body: RequestBody,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): EventOut

    // Keyed like [createMember].
    @POST("families/{familyId}/records")
    suspend fun createRecord(
        @Path("familyId") familyId: String,
        @Body body: RecordCreate,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): RecordOut

    // TWIN: iOS createRecord(bodyJson:); dispatch the frozen attempt.
    @POST("families/{familyId}/records")
    suspend fun createRecord(
        @Path("familyId") familyId: String,
        @Body body: RequestBody,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): RecordOut

    // --- edit / delete (PATCH ignores extra fields like member_id) ---

    @PATCH("families/{familyId}/records/{recordId}")
    suspend fun updateRecord(
        @Path("familyId") familyId: String,
        @Path("recordId") recordId: String,
        @Body body: okhttp3.RequestBody,
    ): RecordOut

    @DELETE("families/{familyId}/records/{recordId}")
    suspend fun deleteRecord(
        @Path("familyId") familyId: String,
        @Path("recordId") recordId: String,
    )

    // Built by ui/CalendarScreen.kt EventCreate.toUpdateBody, so a cleared field reaches the server.
    @PATCH("families/{familyId}/events/{eventId}")
    suspend fun updateEvent(
        @Path("familyId") familyId: String,
        @Path("eventId") eventId: String,
        @Body body: RequestBody,
    ): EventOut

    @DELETE("families/{familyId}/events/{eventId}")
    suspend fun deleteEvent(
        @Path("familyId") familyId: String,
        @Path("eventId") eventId: String,
    )

    @PATCH("families/{familyId}/measurements/{measurementId}")
    suspend fun updateMeasurement(
        @Path("familyId") familyId: String,
        @Path("measurementId") measurementId: String,
        @Body body: MeasurementUpdate,
    ): MeasurementOut

    @DELETE("families/{familyId}/measurements/{measurementId}")
    suspend fun deleteMeasurement(
        @Path("familyId") familyId: String,
        @Path("measurementId") measurementId: String,
    )

    // --- per-person reference ranges ---

    @GET("families/{familyId}/metric-ranges")
    suspend fun metricRanges(
        @Path("familyId") familyId: String,
        @Query("member_id") memberId: String? = null,
    ): List<MetricRangeOut>

    @PUT("families/{familyId}/metric-ranges")
    suspend fun setMetricRange(
        @Path("familyId") familyId: String,
        @Body body: MetricRangeUpsert,
    ): MetricRangeOut

    @PUT("families/{familyId}/metric-ranges/favorite")
    suspend fun setMetricFavorite(
        @Path("familyId") familyId: String,
        @Body body: MetricRangeFavorite,
    ): MetricRangeOut?

    @DELETE("families/{familyId}/metric-ranges/{rangeId}")
    suspend fun deleteMetricRange(
        @Path("familyId") familyId: String,
        @Path("rangeId") rangeId: String,
    )

    // --- ad-hoc dose log ---

    @GET("families/{familyId}/doses")
    suspend fun doses(
        @Path("familyId") familyId: String,
        @Query("member_id") memberId: String? = null,
        @Query("kind") kind: String? = null,
        // Optional window (ISO datetimes). With none, the server defaults to the last 366 days.
        @Query("start") start: String? = null,
        @Query("end") end: String? = null,
        @Query("limit") limit: Int? = null,
    ): List<DoseLogOut>

    @POST("families/{familyId}/doses")
    suspend fun createDose(
        @Path("familyId") familyId: String,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
        @Body body: DoseLogCreate,
    ): DoseLogOut

    // TWIN: iOS createDose(bodyJson:); dispatch the frozen attempt.
    @POST("families/{familyId}/doses")
    suspend fun createDose(
        @Path("familyId") familyId: String,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
        @Body body: RequestBody,
    ): CreateReceipt

    @DELETE("families/{familyId}/doses/{doseId}")
    suspend fun deleteDose(
        @Path("familyId") familyId: String,
        @Path("doseId") doseId: String,
    )

    // --- trigger / pattern-finder (care hub) ---

    @GET("families/{familyId}/condition-pack-catalog")
    suspend fun conditionPackCatalog(
        @Path("familyId") familyId: String,
    ): ConditionPackCatalog

    @GET("families/{familyId}/members/{memberId}/trigger-analysis")
    suspend fun triggerAnalysis(
        @Path("familyId") familyId: String,
        @Path("memberId") memberId: String,
        @Query("pack") pack: String,
        @Query("days") days: Int? = null,
    ): TriggerAnalysisOut

    @GET("families/{familyId}/daily-checkins")
    suspend fun dailyCheckins(
        @Path("familyId") familyId: String,
        @Query("member_id") memberId: String,
    ): List<DailyCheckinOut>

    @POST("families/{familyId}/daily-checkins")
    suspend fun createCheckin(
        @Path("familyId") familyId: String,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
        @Body body: DailyCheckinCreate,
    ): DailyCheckinOut

    // TWIN: iOS createCheckin(bodyJson:); dispatch the frozen attempt.
    @POST("families/{familyId}/daily-checkins")
    suspend fun createCheckin(
        @Path("familyId") familyId: String,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
        @Body body: RequestBody,
    ): CreateReceipt

    // --- POTS active-stand test ---

    @GET("families/{familyId}/stand-tests")
    suspend fun standTests(
        @Path("familyId") f: String,
        @Query("member_id") m: String,
    ): List<StandTestOut>

    @POST("families/{familyId}/stand-tests")
    suspend fun createStandTest(
        @Path("familyId") f: String,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
        @Body body: StandTestCreate,
    ): StandTestOut

    // TWIN: iOS createStandTest(bodyJson:); dispatch the frozen attempt.
    @POST("families/{familyId}/stand-tests")
    suspend fun createStandTest(
        @Path("familyId") f: String,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
        @Body body: RequestBody,
    ): CreateReceipt

    @DELETE("families/{familyId}/stand-tests/{id}")
    suspend fun deleteStandTest(
        @Path("familyId") f: String,
        @Path("id") id: String,
    )

    @GET("families/{familyId}/members/{memberId}/orthostatic-summary")
    suspend fun orthostaticSummary(
        @Path("familyId") f: String,
        @Path("memberId") m: String,
    ): OrthostaticSummaryOut

    // --- clinical assessments (standardized questionnaires) ---

    @GET("families/{familyId}/questionnaire-catalog")
    suspend fun questionnaireCatalog(
        @Path("familyId") familyId: String,
    ): QuestionnaireCatalogOut

    @GET("families/{familyId}/assessments")
    suspend fun assessments(
        @Path("familyId") familyId: String,
        @Query("member_id") memberId: String? = null,
        @Query("questionnaire_key") questionnaireKey: String? = null,
        // Optional window (taken_on dates) + row cap; no default window server-side.
        @Query("start") start: String? = null,
        @Query("end") end: String? = null,
        @Query("limit") limit: Int? = null,
    ): List<AssessmentOut>

    @POST("families/{familyId}/assessments")
    suspend fun createAssessment(
        @Path("familyId") familyId: String,
        @Body body: AssessmentCreate,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): AssessmentOut

    // TWIN: iOS createAssessment(bodyJson:); dispatch the frozen attempt.
    @POST("families/{familyId}/assessments")
    suspend fun createAssessment(
        @Path("familyId") familyId: String,
        @Body body: RequestBody,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): AssessmentOut

    @DELETE("families/{familyId}/assessments/{assessmentId}")
    suspend fun deleteAssessment(
        @Path("familyId") familyId: String,
        @Path("assessmentId") assessmentId: String,
    )

    // --- measurement chart annotations ---

    @GET("families/{familyId}/measurement-annotations")
    suspend fun measurementAnnotations(
        @Path("familyId") familyId: String,
        @Query("member_id") memberId: String? = null,
        @Query("metric_type") metricType: String? = null,
        @Query("custom_metric") customMetric: String? = null,
    ): List<MeasurementAnnotationOut>

    @POST("families/{familyId}/measurement-annotations")
    suspend fun createAnnotation(
        @Path("familyId") familyId: String,
        @Body body: MeasurementAnnotationCreate,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): MeasurementAnnotationOut

    // TWIN: iOS createAnnotation(bodyJson:); dispatch the frozen attempt.
    @POST("families/{familyId}/measurement-annotations")
    suspend fun createAnnotation(
        @Path("familyId") familyId: String,
        @Body body: RequestBody,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): MeasurementAnnotationOut

    @DELETE("families/{familyId}/measurement-annotations/{annotationId}")
    suspend fun deleteAnnotation(
        @Path("familyId") familyId: String,
        @Path("annotationId") annotationId: String,
    )

    // --- sleep ---

    @GET("families/{familyId}/sleep-entries")
    suspend fun sleepEntries(
        @Path("familyId") familyId: String,
        @Query("member_id") memberId: String? = null,
        // Optional window (night_of dates). With none, the server defaults to the last 366 days.
        @Query("start") start: String? = null,
        @Query("end") end: String? = null,
        @Query("limit") limit: Int? = null,
    ): List<SleepEntryOut>

    // 409 when that night is already logged; the `detail` object carries the existing
    // `entry_id` so the client can offer it for editing instead of failing silently.
    @POST("families/{familyId}/sleep-entries")
    suspend fun createSleep(
        @Path("familyId") familyId: String,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
        @Body body: SleepEntryCreate,
    ): CreateReceipt

    // TWIN: iOS createSleep(bodyJson:); dispatch the frozen attempt.
    @POST("families/{familyId}/sleep-entries")
    suspend fun createSleep(
        @Path("familyId") familyId: String,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
        @Body body: RequestBody,
    ): CreateReceipt

    // Edit a night in place. Unset keys are left alone, so a fixed wake time no longer costs
    // the night's encrypted journal text (delete-and-recreate did).
    //
    // Takes a JsonObject, not the DTO: Gson omits null fields, which IS the endpoint's
    // "omitted = unchanged" semantics — so a field the editor means to CLEAR needs an
    // explicit JSON null. Build it with `SleepEntryUpdate.toBody(clear = …)`.
    @PATCH("families/{familyId}/sleep-entries/{entryId}")
    suspend fun updateSleep(
        @Path("familyId") familyId: String,
        @Path("entryId") entryId: String,
        @Body body: okhttp3.RequestBody,
    ): SleepEntryOut

    @DELETE("families/{familyId}/sleep-entries/{entryId}")
    suspend fun deleteSleep(
        @Path("familyId") familyId: String,
        @Path("entryId") entryId: String,
    )

    // --- cycle (menstrual tracking) ---

    @GET("families/{familyId}/cycle-logs")
    suspend fun cycleLogs(
        @Path("familyId") familyId: String,
        @Query("member_id") memberId: String? = null,
        // Bounded read: `since` (YYYY-MM-DD) trims the window, `limit` caps the page server-side.
        @Query("since") since: String? = null,
        @Query("limit") limit: Int? = null,
        @Query("intimacy_only") intimacyOnly: Boolean? = null,
        // The last day read; the same day as `since` reads that one day, however old.
        @Query("until") until: String? = null,
    ): List<CycleLogOut>

    @POST("families/{familyId}/cycle-logs")
    suspend fun logCycle(
        @Path("familyId") familyId: String,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
        @Body body: CycleLogCreate,
    ): CreateReceipt

    // TWIN: iOS logCycle(bodyJson:); dispatch the frozen attempt.
    @POST("families/{familyId}/cycle-logs")
    suspend fun logCycle(
        @Path("familyId") familyId: String,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
        @Body body: RequestBody,
    ): CreateReceipt

    /** PARTIAL day update — POST is a whole-day replace that nulls anything omitted, so a
     *  caller touching one field (e.g. an importer merging one signal) must use this. */
    @PATCH("families/{familyId}/cycle-logs")
    suspend fun patchCycleLog(
        @Path("familyId") familyId: String,
        @Body body: CycleLogPatch,
    ): CycleLogOut

    @POST("families/{familyId}/intimacy-log")
    suspend fun logIntimacy(
        @Path("familyId") familyId: String,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
        @Body body: IntimacyLogCreate,
    ): CycleLogOut

    // TWIN: iOS logIntimacy(bodyJson:); dispatch the frozen attempt.
    @POST("families/{familyId}/intimacy-log")
    suspend fun logIntimacy(
        @Path("familyId") familyId: String,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
        @Body body: RequestBody,
    ): CreateReceipt

    /** Deletes only the version named (its `updated_at`): 409 `cycle_day_conflict` when it changed. */
    @DELETE("families/{familyId}/cycle-logs/{entryId}")
    suspend fun deleteCycle(
        @Path("familyId") familyId: String,
        @Path("entryId") entryId: String,
        @Query("expected_updated_at") expectedUpdatedAt: String,
    )

    @GET("families/{familyId}/cycle-preference")
    suspend fun cyclePreference(
        @Path("familyId") familyId: String,
        @Query("member_id") memberId: String,
    ): CyclePreferenceOut

    @PUT("families/{familyId}/cycle-preference")
    suspend fun setCyclePreference(
        @Path("familyId") familyId: String,
        @Query("member_id") memberId: String,
        @Body body: CyclePreferenceUpdate,
    ): CyclePreferenceOut

    /** PARTIAL preference update — an unsent field keeps its stored value (PUT replaces). */
    @PATCH("families/{familyId}/cycle-preference")
    suspend fun patchCyclePreference(
        @Path("familyId") familyId: String,
        @Query("member_id") memberId: String,
        @Body body: CyclePreferencePatch,
    ): CyclePreferenceOut

    // --- pregnancy (week-by-week, kicks, contractions) ---

    // History page — read through data/HistoryPage.kt's collectors.
    @GET("families/{familyId}/pregnancies")
    suspend fun pregnancies(
        @Path("familyId") familyId: String,
        @Query("member_id") memberId: String? = null,
        @Query("limit") limit: Int = HISTORY_PAGE_LIMIT,
        @Query("cursor") cursor: String? = null,
    ): retrofit2.Response<List<PregnancyOut>>

    @POST("families/{familyId}/pregnancies")
    suspend fun createPregnancy(
        @Path("familyId") familyId: String,
        @Body body: PregnancyCreate,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): PregnancyOut

    // TWIN: iOS createPregnancy(bodyJson:); dispatch the frozen attempt.
    @POST("families/{familyId}/pregnancies")
    suspend fun createPregnancy(
        @Path("familyId") familyId: String,
        @Body body: RequestBody,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): PregnancyOut

    @PATCH("families/{familyId}/pregnancies/{pregnancyId}")
    suspend fun updatePregnancy(
        @Path("familyId") familyId: String,
        @Path("pregnancyId") pregnancyId: String,
        @Body body: PregnancyUpdate,
    ): PregnancyOut

    @DELETE("families/{familyId}/pregnancies/{pregnancyId}")
    suspend fun deletePregnancy(
        @Path("familyId") familyId: String,
        @Path("pregnancyId") pregnancyId: String,
    )

    // History page — read through `pregnancyLogHistory` (data/HistoryPage.kt).
    @GET("families/{familyId}/pregnancy-logs")
    suspend fun pregnancyLogs(
        @Path("familyId") familyId: String,
        @Query("pregnancy_id") pregnancyId: String,
        @Query("start") start: String? = null,
        @Query("end") end: String? = null,
        @Query("limit") limit: Int = HISTORY_PAGE_LIMIT,
        @Query("cursor") cursor: String? = null,
    ): retrofit2.Response<List<PregnancyLogOut>>

    // TWIN: iOS createPregnancyLog(bodyJson:); dispatch the frozen attempt.
    @POST("families/{familyId}/pregnancy-logs")
    suspend fun createPregnancyLog(
        @Path("familyId") familyId: String,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
        @Body body: RequestBody,
    ): CreateReceipt

    @DELETE("families/{familyId}/pregnancy-logs/{logId}")
    suspend fun deletePregnancyLog(
        @Path("familyId") familyId: String,
        @Path("logId") logId: String,
    )

    // --- travel health ---

    @GET("families/{familyId}/travel-catalog")
    suspend fun travelCatalog(@Path("familyId") familyId: String): TravelCatalogOut

    // --- immunizations ---

    @GET("families/{familyId}/immunizations")
    suspend fun immunizations(
        @Path("familyId") familyId: String,
        @Query("member_id") memberId: String? = null,
    ): List<ImmunizationOut>

    // Keyed like [createMember].
    @POST("families/{familyId}/immunizations")
    suspend fun createImmunization(
        @Path("familyId") familyId: String,
        @Body body: ImmunizationCreate,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): ImmunizationOut

    // TWIN: iOS createImmunization(bodyJson:); dispatch the frozen attempt.
    @POST("families/{familyId}/immunizations")
    suspend fun createImmunization(
        @Path("familyId") familyId: String,
        @Body body: RequestBody,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): ImmunizationOut

    @DELETE("families/{familyId}/immunizations/{immId}")
    suspend fun deleteImmunization(
        @Path("familyId") familyId: String,
        @Path("immId") immId: String,
    )

    // --- nutrition ---

    @GET("families/{familyId}/food-entries")
    suspend fun foodEntries(
        @Path("familyId") familyId: String,
        // Null reads the whole family's diary (the offline copy).
        @Query("member_id") memberId: String?,
        @Query("start") start: String? = null,
        @Query("end") end: String? = null,
        @Query("limit") limit: Int = HISTORY_PAGE_LIMIT,
        @Query("cursor") cursor: String? = null,
    ): retrofit2.Response<List<FoodEntryOut>>

    @POST("families/{familyId}/food-entries")
    suspend fun logFood(
        @Path("familyId") familyId: String,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
        @Body body: FoodEntryCreate,
    ): FoodEntryOut

    // TWIN: iOS logFood(bodyJson:); dispatch the frozen attempt.
    @POST("families/{familyId}/food-entries")
    suspend fun logFood(
        @Path("familyId") familyId: String,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
        @Body body: RequestBody,
    ): CreateReceipt

    @DELETE("families/{familyId}/food-entries/{entryId}")
    suspend fun deleteFood(
        @Path("familyId") familyId: String,
        @Path("entryId") entryId: String,
    )

    @GET("families/{familyId}/food-catalog")
    suspend fun foodCatalog(
        @Path("familyId") familyId: String,
        @Query("q") q: String = "",
        // `X-Catalogue-Scope` says suggestions|full (read via `catalogueAnswer()`).
    ): retrofit2.Response<List<FoodCatalogItemOut>>

    @POST("families/{familyId}/food-catalog")
    suspend fun createFood(
        @Path("familyId") familyId: String,
        @Body body: FoodCatalogCreate,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): FoodCatalogItemOut

    // TWIN: iOS createFood(bodyJson:); dispatch the frozen attempt.
    @POST("families/{familyId}/food-catalog")
    suspend fun createFood(
        @Path("familyId") familyId: String,
        @Body body: RequestBody,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): FoodCatalogItemOut

    // Foods commonly high in one nutrient (USDA only — see the backend docstring). Empty
    // until an operator has imported USDA data; the caller hides the section on an empty list.
    @GET("families/{familyId}/food-catalog/sources")
    suspend fun nutrientSources(
        @Path("familyId") familyId: String,
        @Query("nutrient") nutrient: String,
        @Query("limit") limit: Int = 5,
    ): List<NutrientSourceOut>

    @GET("families/{familyId}/nutrition-goal")
    suspend fun nutritionGoal(
        @Path("familyId") familyId: String,
        @Query("member_id") memberId: String,
    ): NutritionGoalOut

    @PUT("families/{familyId}/nutrition-goal")
    suspend fun setNutritionGoal(
        @Path("familyId") familyId: String,
        @Query("member_id") memberId: String,
        @Body body: NutritionGoalUpdate,
    ): NutritionGoalOut

    // --- food estimate (describe or photograph a meal) ---

    // What this deployment can actually do. 404 = the feature is absent; the whole
    // Estimate affordance hides rather than failing on first use.
    @GET("families/{familyId}/food-estimate/status")
    suspend fun foodEstimateStatus(@Path("familyId") familyId: String): FoodEstimateStatusOut

    @POST("families/{familyId}/food-estimate/consent")
    suspend fun grantFoodEstimateConsent(@Path("familyId") familyId: String)

    @DELETE("families/{familyId}/food-estimate/consent")
    suspend fun withdrawFoodEstimateConsent(@Path("familyId") familyId: String)

    // The plate is uploaded ONCE and its id passed to the estimator and then the batch,
    // so confirming doesn't re-send the bytes.
    @Multipart
    @POST("families/{familyId}/meal-photos")
    suspend fun uploadMealPhoto(
        @Path("familyId") familyId: String,
        @Part("member_id") memberId: RequestBody,
        @Part("logged_on") loggedOn: RequestBody,
        @Part("meal") meal: RequestBody,
        @Part file: MultipartBody.Part,
        // Its own key, separate from the later batch confirmation's.
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): MealPhotoOut

    @GET("families/{familyId}/meal-photos/{photoId}")
    suspend fun mealPhoto(
        @Path("familyId") familyId: String,
        @Path("photoId") photoId: String,
    ): ResponseBody

    @DELETE("families/{familyId}/meal-photos/{photoId}")
    suspend fun deleteMealPhoto(
        @Path("familyId") familyId: String,
        @Path("photoId") photoId: String,
    )

    // Proposes rows; writes nothing. The user edits and confirms via foodEntriesBatch.
    @POST("families/{familyId}/food-estimate")
    suspend fun foodEstimate(
        @Path("familyId") familyId: String,
        @Body body: FoodEstimateRequest,
    ): FoodEstimateOut

    @POST("families/{familyId}/food-entries/batch")
    suspend fun logFoodBatch(
        @Path("familyId") familyId: String,
        @Body body: FoodEntryBatch,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): FoodBatchCreateResult

    // TWIN: iOS logFoodBatch(bodyJson:); dispatch the frozen attempt.
    @POST("families/{familyId}/food-entries/batch")
    suspend fun logFoodBatch(
        @Path("familyId") familyId: String,
        @Body body: RequestBody,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): FoodBatchCreateResult

    // --- saved meals (meal presets) ---

    @GET("families/{familyId}/meal-presets")
    suspend fun mealPresets(@Path("familyId") familyId: String): List<MealPresetOut>

    @POST("families/{familyId}/meal-presets")
    suspend fun createMealPreset(
        @Path("familyId") familyId: String,
        @Body body: MealPresetCreate,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): MealPresetOut

    // TWIN: iOS createMealPreset(bodyJson:); dispatch the frozen attempt.
    @POST("families/{familyId}/meal-presets")
    suspend fun createMealPreset(
        @Path("familyId") familyId: String,
        @Body body: RequestBody,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): MealPresetOut

    @DELETE("families/{familyId}/meal-presets/{presetId}")
    suspend fun deleteMealPreset(
        @Path("familyId") familyId: String,
        @Path("presetId") presetId: String,
    )

    @POST("families/{familyId}/meal-presets/{presetId}/log")
    suspend fun logMealPreset(
        @Path("familyId") familyId: String,
        @Path("presetId") presetId: String,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
        @Body body: MealPresetLog,
    ): FoodEntryOut

    // TWIN: iOS logMealPreset(bodyJson:); dispatch the frozen attempt.
    @POST("families/{familyId}/meal-presets/{presetId}/log")
    suspend fun logMealPreset(
        @Path("familyId") familyId: String,
        @Path("presetId") presetId: String,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
        @Body body: RequestBody,
    ): CreateReceipt

    // --- exercise / workouts ---

    @GET("families/{familyId}/exercise-catalog")
    suspend fun exerciseCatalog(
        @Path("familyId") familyId: String,
        @Query("q") q: String = "",
        @Query("category") category: String? = null,
        @Query("equipment") equipment: String? = null,
        // `X-Catalogue-Scope` says suggestions|full (read via `catalogueAnswer()`).
    ): retrofit2.Response<List<ExerciseCatalogItemOut>>

    @POST("families/{familyId}/exercise-catalog")
    suspend fun createExercise(
        @Path("familyId") familyId: String,
        @Body body: ExerciseCatalogItemOut,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): ExerciseCatalogItemOut

    // TWIN: iOS createExercise(bodyJson:); dispatch the frozen attempt.
    @POST("families/{familyId}/exercise-catalog")
    suspend fun createExercise(
        @Path("familyId") familyId: String,
        @Body body: RequestBody,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): ExerciseCatalogItemOut

    @GET("families/{familyId}/workout-sessions")
    suspend fun workoutSessions(
        @Path("familyId") familyId: String,
        @Query("member_id") memberId: String,
        // History page, at most 500 per page — read through `workoutSessionHistory`.
        @Query("start") start: String? = null,
        @Query("end") end: String? = null,
        @Query("limit") limit: Int = HISTORY_PAGE_LIMIT,
        @Query("cursor") cursor: String? = null,
    ): retrofit2.Response<List<WorkoutSessionOut>>

    @POST("families/{familyId}/assistant/chat")
    suspend fun assistantChat(
        @Path("familyId") familyId: String,
        @Body body: AssistantChatRequest,
    ): AssistantResponse

    @Streaming
    @POST("families/{familyId}/assistant/chat/stream")
    suspend fun assistantChatStream(
        @Path("familyId") familyId: String,
        @Body body: AssistantChatRequest,
    ): ResponseBody

    @GET("families/{familyId}/assistant/status")
    suspend fun assistantStatus(
        @Path("familyId") familyId: String,
    ): AssistantStatus

    @GET("families/{familyId}/assistant/threads")
    suspend fun assistantThreads(
        @Path("familyId") familyId: String,
    ): List<AssistantThreadSummary>

    @POST("families/{familyId}/assistant/threads")
    suspend fun createAssistantThread(
        @Path("familyId") familyId: String,
        @Body body: AssistantThreadCreate,
    ): AssistantThreadSummary

    @GET("families/{familyId}/assistant/threads/{threadId}")
    suspend fun assistantThread(
        @Path("familyId") familyId: String,
        @Path("threadId") threadId: String,
    ): AssistantThreadDetail

    @PATCH("families/{familyId}/assistant/threads/{threadId}")
    suspend fun renameAssistantThread(
        @Path("familyId") familyId: String,
        @Path("threadId") threadId: String,
        @Body body: AssistantThreadRename,
    ): AssistantThreadSummary

    @DELETE("families/{familyId}/assistant/threads/{threadId}")
    suspend fun deleteAssistantThread(
        @Path("familyId") familyId: String,
        @Path("threadId") threadId: String,
    )

    @POST("families/{familyId}/workout-sessions")
    suspend fun logWorkout(
        @Path("familyId") familyId: String,
        @Body body: WorkoutSessionCreate,
        // A health-sync workout carries its own per-request key.
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): CreateReceipt

    // TWIN: iOS logWorkout(bodyJson:); dispatch the frozen attempt.
    @POST("families/{familyId}/workout-sessions")
    suspend fun logWorkout(
        @Path("familyId") familyId: String,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
        @Body body: RequestBody,
    ): CreateReceipt

    @PUT("families/{familyId}/workout-sessions/{sessionId}")
    suspend fun updateWorkout(
        @Path("familyId") familyId: String,
        @Path("sessionId") sessionId: String,
        @Body body: WorkoutSessionCreate,
    ): WorkoutSessionOut

    @DELETE("families/{familyId}/workout-sessions/{sessionId}")
    suspend fun deleteWorkout(
        @Path("familyId") familyId: String,
        @Path("sessionId") sessionId: String,
    )

    // The decrypted GPS track for one session (lazy — never in the session list).
    @GET("families/{familyId}/workout-sessions/{sessionId}/route")
    suspend fun workoutRoute(
        @Path("familyId") familyId: String,
        @Path("sessionId") sessionId: String,
    ): WorkoutRouteOut

    // Import a GPS route file (GPX/TCX/FIT) as a cardio workout — parsed server-side, no egress.
    @Multipart
    @POST("families/{familyId}/workout-sessions/import")
    suspend fun importWorkoutRoute(
        @Path("familyId") familyId: String,
        @Part("member_id") memberId: RequestBody,
        @Part file: MultipartBody.Part,
        // A retried import after a lost answer replays the imported workout.
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): WorkoutSessionOut

    @GET("families/{familyId}/workout-routines")
    suspend fun workoutRoutines(@Path("familyId") familyId: String): List<RoutineOut>

    @POST("families/{familyId}/workout-routines")
    suspend fun createRoutine(
        @Path("familyId") familyId: String,
        @Body body: RoutineCreate,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): RoutineOut

    // TWIN: iOS createRoutine(bodyJson:); dispatch the frozen attempt.
    @POST("families/{familyId}/workout-routines")
    suspend fun createRoutine(
        @Path("familyId") familyId: String,
        @Body body: RequestBody,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): RoutineOut

    @PATCH("families/{familyId}/workout-routines/{routineId}")
    suspend fun updateRoutine(
        @Path("familyId") familyId: String,
        @Path("routineId") routineId: String,
        @Body body: RoutineUpdate,
    ): RoutineOut

    @DELETE("families/{familyId}/workout-routines/{routineId}")
    suspend fun deleteRoutine(
        @Path("familyId") familyId: String,
        @Path("routineId") routineId: String,
    )

    @GET("connections/{connectionId}/shared-routines")
    suspend fun sharedRoutines(
        @Path("connectionId") connectionId: String,
        @Query("family_id") familyId: String,
    ): List<RoutineOut>

    @POST("connections/{connectionId}/copy-routine")
    suspend fun copyRoutine(
        @Path("connectionId") connectionId: String,
        @Query("family_id") familyId: String,
        @Body body: RoutineCopy,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): RoutineOut

    // TWIN: iOS copyRoutine(bodyJson:); dispatch the frozen attempt.
    @POST("connections/{connectionId}/copy-routine")
    suspend fun copyRoutine(
        @Path("connectionId") connectionId: String,
        @Query("family_id") familyId: String,
        @Body body: RequestBody,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): RoutineOut

    @GET("families/{familyId}/workout-plans")
    suspend fun workoutPlans(@Path("familyId") familyId: String): List<WorkoutPlanOut>

    @POST("families/{familyId}/workout-plans")
    suspend fun createWorkoutPlan(
        @Path("familyId") familyId: String,
        @Body body: WorkoutPlanCreate,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): WorkoutPlanOut

    // TWIN: iOS createWorkoutPlan(bodyJson:); dispatch the frozen attempt.
    @POST("families/{familyId}/workout-plans")
    suspend fun createWorkoutPlan(
        @Path("familyId") familyId: String,
        @Body body: RequestBody,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): WorkoutPlanOut

    @DELETE("families/{familyId}/workout-plans/{planId}")
    suspend fun deleteWorkoutPlan(
        @Path("familyId") familyId: String,
        @Path("planId") planId: String,
    )

    @GET("families/{familyId}/workout-goal")
    suspend fun workoutGoal(
        @Path("familyId") familyId: String,
        @Query("member_id") memberId: String,
    ): WorkoutGoalOut

    @PUT("families/{familyId}/workout-goal")
    suspend fun setWorkoutGoal(
        @Path("familyId") familyId: String,
        @Query("member_id") memberId: String,
        @Body body: WorkoutGoalUpdate,
    ): WorkoutGoalOut

    // --- supplements ---

    @GET("families/{familyId}/supplements")
    suspend fun supplements(
        @Path("familyId") familyId: String,
        @Query("member_id") memberId: String? = null,
        @Query("include_inactive") includeInactive: Boolean = false,
        @Query("kind") kind: String? = null,
    ): List<SupplementOut>

    // Keyed like [createMember].
    @POST("families/{familyId}/supplements")
    suspend fun addSupplement(
        @Path("familyId") familyId: String,
        @Body body: SupplementCreate,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): SupplementOut

    // TWIN: iOS addSupplement(bodyJson:); dispatch the frozen attempt.
    @POST("families/{familyId}/supplements")
    suspend fun addSupplement(
        @Path("familyId") familyId: String,
        @Body body: RequestBody,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): SupplementOut

    // Takes ready-written JSON, not the DTO: Gson omits null fields and the endpoint reads an
    // omitted key as unchanged, so the edit dialog's clearing of the legacy `timing` needs an
    // explicit JSON null. Not a JsonObject either: the converter's default Gson writer silently
    // drops a JsonNull member. Build it with `SupplementUpdate.toBody` (or `supplementEditBody`)
    // in ui/SupplementsScreen.kt; QuickDoseRowsTest pins the bytes this sends.
    // The edit dialog's Save keys it (an edit can carry a supply count, which a resend after a
    // lost answer would record twice); the server answers a replay with the item as it now stands
    // and changes nothing. The one-field pause/resume patches stay un-keyed.
    // TWIN: web api.updateSupplement / iOS updateSupplement(idempotencyKey:).
    @PATCH("families/{familyId}/supplements/{supplementId}")
    suspend fun updateSupplement(
        @Path("familyId") familyId: String,
        @Path("supplementId") supplementId: String,
        @Body body: RequestBody,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): SupplementOut

    @DELETE("families/{familyId}/supplements/{supplementId}")
    suspend fun deleteSupplement(
        @Path("familyId") familyId: String,
        @Path("supplementId") supplementId: String,
    )

    @POST("families/{familyId}/supplements/{supplementId}/log")
    suspend fun logSupplement(
        @Path("familyId") familyId: String,
        @Path("supplementId") supplementId: String,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
        @Body body: SupplementIntakeCreate,
    ): SupplementIntakeOut

    // TWIN: iOS logSupplement(bodyJson:); dispatch the frozen attempt.
    @POST("families/{familyId}/supplements/{supplementId}/log")
    suspend fun logSupplement(
        @Path("familyId") familyId: String,
        @Path("supplementId") supplementId: String,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
        @Body body: RequestBody,
    ): CreateReceipt

    // Medication supply. A refill or a count, keyed
    // like [addSupplement] so a Retry after a lost answer replays it (the server answers the current
    // item and writes nothing); dispatch the frozen attempt. Online only: never queued.
    // TWIN: web api.recordSupplyStock / iOS recordSupplyStock.
    @POST("families/{familyId}/supplements/{supplementId}/stock")
    suspend fun recordSupplyStock(
        @Path("familyId") familyId: String,
        @Path("supplementId") supplementId: String,
        @Body body: RequestBody,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): SupplementOut

    // The supply history, newest first, at most 100 entries, each in its own unit.
    @GET("families/{familyId}/supplements/{supplementId}/stock")
    suspend fun listSupplyStock(
        @Path("familyId") familyId: String,
        @Path("supplementId") supplementId: String,
    ): List<StockEventOut>

    // Removes one `removable` entry. No Idempotency-Key: a 404 on our own retry means it is gone.
    @DELETE("families/{familyId}/supplements/{supplementId}/stock/{eventId}")
    suspend fun deleteSupplyStock(
        @Path("familyId") familyId: String,
        @Path("supplementId") supplementId: String,
        @Path("eventId") eventId: String,
    ): SupplementOut

    @GET("families/{familyId}/supplement-intakes")
    suspend fun supplementIntakes(
        @Path("familyId") familyId: String,
        @Query("supplement_id") supplementId: String? = null,
        @Query("member_id") memberId: String? = null,
        @Query("start") start: String? = null,
        @Query("end") end: String? = null,
        // With no start, the server defaults to the last 366 days (heatmap max window is 1Y).
        @Query("limit") limit: Int? = null,
        // IANA account zone (needs start and end): timestamped intakes match by their instant's
        // day in that zone, date-only ones by taken_on.
        @Query("day_timezone") dayTimezone: String? = null,
    ): List<SupplementIntakeOut>

    @DELETE("families/{familyId}/supplement-intakes/{intakeId}")
    suspend fun deleteSupplementIntake(
        @Path("familyId") familyId: String,
        @Path("intakeId") intakeId: String,
    )

    @GET("families/{familyId}/supplement-catalog")
    suspend fun supplementCatalog(
        @Path("familyId") familyId: String,
        @Query("q") q: String = "",
        @Query("kind") kind: String? = null,
        // `X-Catalogue-Scope` says suggestions|full (read via `catalogueAnswer()`).
    ): retrofit2.Response<List<SupplementCatalogItemOut>>

    @POST("families/{familyId}/supplement-catalog")
    suspend fun createSupplementCatalog(
        @Path("familyId") familyId: String,
        @Body body: SupplementCatalogCreate,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): SupplementCatalogItemOut

    // TWIN: iOS createSupplementCatalog(bodyJson:); dispatch the frozen attempt.
    @POST("families/{familyId}/supplement-catalog")
    suspend fun createSupplementCatalog(
        @Path("familyId") familyId: String,
        @Body body: RequestBody,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): SupplementCatalogItemOut

    // --- integrations (server-pulled sources) ---

    @GET("families/{familyId}/integrations")
    suspend fun integrations(@Path("familyId") familyId: String): List<IntegrationOut>

    // OAuth wearable connectors (Withings/Oura/Fitbit/Dexcom). native=true → the vendor redirects
    // to the dossiermd:// custom scheme so the connect finishes in-app.
    @GET("families/{familyId}/integrations/oauth/{provider}/authorize")
    suspend fun oauthAuthorize(
        @Path("familyId") familyId: String,
        @Path("provider") provider: String,
        @Query("member_id") memberId: String,
        @Query("native") native: Boolean = true,
    ): OAuthAuthorizeOut

    @POST("families/{familyId}/integrations/oauth/{provider}/complete")
    suspend fun completeOauth(
        @Path("familyId") familyId: String,
        @Path("provider") provider: String,
        @Body body: OAuthComplete,
    ): IntegrationOut

    @POST("families/{familyId}/integrations/{integrationId}/sync")
    suspend fun syncIntegration(
        @Path("familyId") familyId: String,
        @Path("integrationId") integrationId: String,
    ): IntegrationOut

    @DELETE("families/{familyId}/integrations/{integrationId}")
    suspend fun deleteIntegration(
        @Path("familyId") familyId: String,
        @Path("integrationId") integrationId: String,
    )

    // --- family users / memberships + invitations ---

    @GET("families/{familyId}/memberships")
    suspend fun memberships(@Path("familyId") familyId: String): List<MembershipOut>

    @PATCH("families/{familyId}/memberships/{userId}")
    suspend fun updateMembership(
        @Path("familyId") familyId: String,
        @Path("userId") userId: String,
        @Body body: MembershipUpdate,
    ): MembershipOut

    @POST("families/{familyId}/memberships/{userId}/confirm-role")
    suspend fun confirmMembershipRole(@Path("familyId") familyId: String, @Path("userId") userId: String): MembershipOut

    @POST("families/{familyId}/memberships/{userId}/decline-role")
    suspend fun declineMembershipRole(@Path("familyId") familyId: String, @Path("userId") userId: String): MembershipOut

    @DELETE("families/{familyId}/memberships/{userId}")
    suspend fun removeMembership(
        @Path("familyId") familyId: String,
        @Path("userId") userId: String,
    )

    @GET("units/{familyId}/invitations")
    suspend fun invitations(@Path("familyId") familyId: String): List<InvitationOut>

    // Keyed like [createMember]. A replay answers with `token: null` — the raw token is shown
    // once — so the caller points at Resend for a shareable link.
    @POST("units/{familyId}/invitations")
    suspend fun inviteMember(
        @Path("familyId") familyId: String,
        @Body body: InvitationCreate,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
        @Header("X-Step-Up-Token") stepUpToken: String? = null,
    ): InvitationOut

    // TWIN: iOS inviteMember(bodyJson:); dispatch the frozen attempt.
    @POST("units/{familyId}/invitations")
    suspend fun inviteMember(
        @Path("familyId") familyId: String,
        @Body body: RequestBody,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
        @Header("X-Step-Up-Token") stepUpToken: String? = null,
    ): InvitationOut

    @DELETE("units/{familyId}/invitations/{invitationId}")
    suspend fun cancelInvitation(
        @Path("familyId") familyId: String,
        @Path("invitationId") invitationId: String,
    )

    @POST("units/{familyId}/invitations/{invitationId}/resend")
    suspend fun resendInvitation(
        @Path("familyId") familyId: String,
        @Path("invitationId") invitationId: String,
        @Header("X-Step-Up-Token") stepUpToken: String? = null,
    ): InvitationOut

    // --- automatic family sharing policy ---

    @GET("families/{familyId}/sharing-policy")
    suspend fun sharingPolicy(@Path("familyId") familyId: String): SharingPolicyOut

    // A widening change answers a sharing 428; send it through the sharing step-up helper.
    @PUT("families/{familyId}/sharing-policy")
    suspend fun updateSharingPolicy(
        @Path("familyId") familyId: String,
        @Body body: SharingPolicyUpdate,
        @Header("X-Step-Up-Token") stepUpToken: String? = null,
    ): SharingPolicyOut

    // --- document measurement extraction + temporary share links ---

    @POST("families/{familyId}/documents/{documentId}/extract")
    suspend fun extractDocument(
        @Path("familyId") familyId: String,
        @Path("documentId") documentId: String,
        @Query("date_format") dateFormat: String? = null,
    ): DocumentExtract

    // Extract candidate LAB ANALYTES from a report, for saving as one lab panel.
    @POST("families/{familyId}/documents/{documentId}/lab-extract")
    suspend fun labExtractDocument(
        @Path("familyId") familyId: String,
        @Path("documentId") documentId: String,
        @Query("date_format") dateFormat: String? = null,
    ): DocumentLabExtract

    // Re-run text extraction (incl. OCR) on a document — e.g. a scan showing "Not parsed".
    @POST("families/{familyId}/documents/{documentId}/reparse")
    suspend fun reparseDocument(
        @Path("familyId") familyId: String,
        @Path("documentId") documentId: String,
    ): DocumentOut

    // Link / unlink a document to a medical record (condition, medication, …).
    @POST("families/{familyId}/documents/{documentId}/links")
    suspend fun linkDocument(
        @Path("familyId") familyId: String,
        @Path("documentId") documentId: String,
        @Body body: DocumentLinkCreate,
    ): DocumentOut

    @DELETE("families/{familyId}/documents/{documentId}/links/{recordId}")
    suspend fun unlinkDocument(
        @Path("familyId") familyId: String,
        @Path("documentId") documentId: String,
        @Path("recordId") recordId: String,
    )

    // Everything linked to one record: direct documents AND whole collections (metadata only).
    // Twins: web api.recordDocumentLinks / iOS ApiService.recordDocumentLinks. Not vaulted.
    @GET("families/{familyId}/records/{recordId}/document-links")
    suspend fun recordDocumentLinks(
        @Path("familyId") familyId: String,
        @Path("recordId") recordId: String,
    ): RecordDocumentsOut

    // Link / unlink a whole collection (e.g. a scan study) to a medical record.
    @POST("families/{familyId}/collections/{collectionId}/links")
    suspend fun linkCollectionRecord(
        @Path("familyId") familyId: String,
        @Path("collectionId") collectionId: String,
        @Body body: DocumentLinkCreate,
    ): CollectionDetailOut

    @DELETE("families/{familyId}/collections/{collectionId}/links/{recordId}")
    suspend fun unlinkCollectionRecord(
        @Path("familyId") familyId: String,
        @Path("collectionId") collectionId: String,
        @Path("recordId") recordId: String,
    )

    @GET("families/{familyId}/documents/{documentId}/share-links")
    suspend fun shareLinks(
        @Path("familyId") familyId: String,
        @Path("documentId") documentId: String,
    ): List<ShareLinkOut>

    @POST("families/{familyId}/documents/{documentId}/share-links")
    suspend fun createShareLink(
        @Path("familyId") familyId: String,
        @Path("documentId") documentId: String,
        @Body body: ShareLinkCreate,
        @Header("X-Step-Up-Token") stepUpToken: String? = null,
    ): ShareLinkOut

    @DELETE("families/{familyId}/document-share-links/{linkId}")
    suspend fun revokeShareLink(
        @Path("familyId") familyId: String,
        @Path("linkId") linkId: String,
    )

    // Central "Sharing & access" overview: every active outbound grant in one list.
    @GET("families/{familyId}/shares/overview")
    suspend fun sharesOverview(@Path("familyId") familyId: String): SharesOverview

    @DELETE("families/{familyId}/share-history/{linkId}")
    suspend fun clearShareHistoryItem(
        @Path("familyId") familyId: String,
        @Path("linkId") linkId: String,
    )

    @POST("families/{familyId}/share-history/clear")
    suspend fun clearShareHistory(@Path("familyId") familyId: String)

    // Global search across people, documents, records (decrypted titles), and lab panels.
    // Twins: web api.search / iOS ApiService.search; only foreground search opts in.
    @GET("families/{familyId}/search")
    suspend fun search(
        @Path("familyId") familyId: String,
        @Query("q") q: String,
        @Query("include_own_private_regimen") includeOwnPrivateRegimen: Boolean = false,
    ): SearchResults

    @POST("families/{familyId}/shares/{sharedId}/revoke")
    suspend fun revokeRecordShare(
        @Path("familyId") familyId: String,
        @Path("sharedId") sharedId: String,
    ): retrofit2.Response<Unit>

    @GET("families/{familyId}/collections/{collectionId}/share-links")
    suspend fun collectionShareLinks(
        @Path("familyId") familyId: String,
        @Path("collectionId") collectionId: String,
    ): List<ShareLinkOut>

    @POST("families/{familyId}/collections/{collectionId}/share-links")
    suspend fun createCollectionShareLink(
        @Path("familyId") familyId: String,
        @Path("collectionId") collectionId: String,
        @Body body: ShareLinkCreate,
        @Header("X-Step-Up-Token") stepUpToken: String? = null,
    ): ShareLinkOut

    // Site administration lives in the SEPARATE operator console app — this patient
    // app carries no admin endpoints.

    // --- feature flags + self profile ---
    // Resolved {key: bool} flag map for the current user; missing values are unavailable.
    @GET("feature-flags")
    suspend fun featureFlags(@Query("family_id") familyId: String? = null): Map<String, Boolean>

    @PATCH("me")
    suspend fun updateProfile(@Body body: ProfileUpdate): Me

    // --- barcode lookup (served entirely locally from the catalog; 404 if absent) ---
    @GET("families/{familyId}/food-barcode/{barcode}")
    suspend fun foodBarcode(
        @Path("familyId") familyId: String,
        @Path("barcode") barcode: String,
    ): FoodCatalogItemOut

    // --- health-history intake (guided questionnaire) ---
    // The Tier-0 question set the wizard renders generically.
    @GET("families/{familyId}/intake-catalog")
    suspend fun intakeCatalog(
        @Path("familyId") familyId: String,
    ): IntakeCatalogOut

    // Owner/member filling in-app: records + applies immediately (status="applied"). Keyed like
    // [createMember]: a replay returns the first submission and applies the history once.
    @POST("families/{familyId}/members/{memberId}/intake-submissions")
    suspend fun submitIntake(
        @Path("familyId") familyId: String,
        @Path("memberId") memberId: String,
        @Body body: IntakeSubmissionCreate,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): IntakeSubmissionOut

    // TWIN: iOS submitIntake(bodyJson:); dispatch the frozen attempt.
    @POST("families/{familyId}/members/{memberId}/intake-submissions")
    suspend fun submitIntake(
        @Path("familyId") familyId: String,
        @Path("memberId") memberId: String,
        @Body body: RequestBody,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): IntakeSubmissionOut

    // Review queue — link-sourced submissions land PENDING. A metadata-only history page:
    // `member_id` filters on the server, `X-Next-Cursor` names the older page. Read through
    // `intakeSubmissionHistory` (data/HistoryPage.kt), never directly.
    @GET("families/{familyId}/intake-submissions")
    suspend fun intakeSubmissions(
        @Path("familyId") familyId: String,
        @Query("status") status: String? = null,
        @Query("member_id") memberId: String? = null,
        @Query("limit") limit: Int = HISTORY_PAGE_LIMIT,
        @Query("cursor") cursor: String? = null,
    ): retrofit2.Response<List<IntakeSubmissionSummaryOut>>

    // One submission with its saved answers, read only when its details are opened. Connected-only.
    @GET("families/{familyId}/intake-submissions/{submissionId}")
    suspend fun intakeSubmission(
        @Path("familyId") familyId: String,
        @Path("submissionId") submissionId: String,
    ): IntakeSubmissionOut

    @POST("families/{familyId}/intake-submissions/{submissionId}/apply")
    suspend fun applyIntakeSubmission(
        @Path("familyId") familyId: String,
        @Path("submissionId") submissionId: String,
    ): IntakeSubmissionOut

    @POST("families/{familyId}/intake-submissions/{submissionId}/reject")
    suspend fun rejectIntakeSubmission(
        @Path("familyId") familyId: String,
        @Path("submissionId") submissionId: String,
    ): IntakeSubmissionOut

    // Capability links a relative (no account) opens to submit a history for this person.
    @POST("families/{familyId}/members/{memberId}/intake-links")
    suspend fun createIntakeLink(
        @Path("familyId") familyId: String,
        @Path("memberId") memberId: String,
        @Body body: IntakeLinkCreate,
        @Header("X-Step-Up-Token") stepUpToken: String? = null,
    ): IntakeLinkOut

    @GET("families/{familyId}/members/{memberId}/intake-links")
    suspend fun intakeLinks(
        @Path("familyId") familyId: String,
        @Path("memberId") memberId: String,
    ): List<IntakeLinkOut>

    @DELETE("families/{familyId}/intake-links/{linkId}")
    suspend fun deleteIntakeLink(
        @Path("familyId") familyId: String,
        @Path("linkId") linkId: String,
    )

    // ── Voice assistant ──────────────────────────────────────────────────────
    // Parse an on-device transcript into proposed actions (nothing is saved). `apply-batch`
    // commits the confirmed actions in ONE transaction; the Idempotency-Key (one per confirm
    // attempt, reused on a retry of it) makes a re-sent tap a no-op. Gated by the `voice`
    // feature flag (404 when off).
    @POST("families/{familyId}/voice-intent")
    suspend fun voiceIntent(
        @Path("familyId") familyId: String,
        @Body body: VoiceIntentRequest,
    ): VoiceIntentOut

    @POST("families/{familyId}/voice-intent/apply-batch")
    suspend fun voiceIntentApplyBatch(
        @Path("familyId") familyId: String,
        @Header("Idempotency-Key") idempotencyKey: String,
        @Body body: VoiceApplyBatch,
    ): VoiceApplyBatchOut

    // TWIN: iOS voiceIntentApplyBatch(bodyJson:); dispatch the frozen attempt.
    @POST("families/{familyId}/voice-intent/apply-batch")
    suspend fun voiceIntentApplyBatch(
        @Path("familyId") familyId: String,
        @Header("Idempotency-Key") idempotencyKey: String,
        @Body body: RequestBody,
    ): VoiceApplyBatchOut
    // Keyed like [createMember]: an unkeyed retry logs a second reading stamped with the server's
    // "now".
    @POST("families/{familyId}/voice-intent/apply")
    suspend fun voiceIntentApply(
        @Path("familyId") familyId: String,
        @Body body: VoiceApplyRequest,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): VoiceApplyOut

    // TWIN: iOS voiceIntentApply(bodyJson:); dispatch the frozen attempt.
    @POST("families/{familyId}/voice-intent/apply")
    suspend fun voiceIntentApply(
        @Path("familyId") familyId: String,
        @Body body: RequestBody,
        @Header("Idempotency-Key") idempotencyKey: String? = null,
    ): VoiceApplyOut

    // ── Email in ─────────────────────────────────────────────────────────────
    // The login's forwarding address + trusted senders (user-scoped) and the family Inbox
    // (caller's own items only). All 404 when `email_in` is off or the instance isn't
    // configured. Method names are the iOS twin's — keep them identical.
    @GET("me/inbound-address")
    suspend fun inboundAddress(): InboundAddressOut

    @POST("me/inbound-address")
    suspend fun updateInboundAddress(@Body body: InboundAddressAction): InboundAddressOut

    @GET("me/trusted-senders")
    suspend fun trustedSenders(): List<TrustedSenderOut>

    @POST("me/trusted-senders")
    suspend fun addTrustedSender(@Body body: TrustedSenderCreate): TrustedSenderOut

    @DELETE("me/trusted-senders/{senderId}")
    suspend fun removeTrustedSender(@Path("senderId") senderId: String)

    @GET("families/{familyId}/inbox")
    suspend fun inbox(@Path("familyId") familyId: String): List<InboxItemOut>

    @GET("families/{familyId}/inbox/counts")
    suspend fun inboxCounts(@Path("familyId") familyId: String): InboxCountsOut

    @GET("families/{familyId}/inbox/{itemId}")
    suspend fun inboxItem(
        @Path("familyId") familyId: String,
        @Path("itemId") itemId: String,
    ): InboxItemDetailOut

    @Streaming
    @GET("families/{familyId}/inbox/{itemId}/parts/{partId}")
    suspend fun inboxPart(
        @Path("familyId") familyId: String,
        @Path("itemId") itemId: String,
        @Path("partId") partId: String,
    ): ResponseBody

    @POST("families/{familyId}/inbox/{itemId}/accept")
    suspend fun acceptInboxItem(
        @Path("familyId") familyId: String,
        @Path("itemId") itemId: String,
        @Body body: InboxAcceptRequest,
    ): InboxItemOut

    @POST("families/{familyId}/inbox/{itemId}/discard")
    suspend fun discardInboxItem(
        @Path("familyId") familyId: String,
        @Path("itemId") itemId: String,
    )

    @POST("families/{familyId}/inbox/{itemId}/retry")
    suspend fun retryInboxItem(
        @Path("familyId") familyId: String,
        @Path("itemId") itemId: String,
    ): InboxItemOut

    @POST("families/{familyId}/inbox/{itemId}/file")
    suspend fun fileInboxItem(
        @Path("familyId") familyId: String,
        @Path("itemId") itemId: String,
        @Body body: InboxFileRequest,
    ): InboxFileResult

}
