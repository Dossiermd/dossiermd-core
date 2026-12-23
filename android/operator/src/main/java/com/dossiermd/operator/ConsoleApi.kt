package com.dossiermd.operator

import retrofit2.http.Body
import retrofit2.http.DELETE
import retrofit2.http.GET
import retrofit2.http.Header
import retrofit2.http.Headers
import retrofit2.http.POST
import retrofit2.http.PUT
import retrofit2.http.Path
import retrofit2.http.Query

/** Marks a request that belongs to a sign-in or a sign-out; [Console] adds the rest of its proof. */
private const val CEREMONY = "X-Session-Transport: browser"

private const val RECEIPT = "X-Operator-Step-Up"

/** The console API. scripts/check_android_routes.py compares it with openapi.json. */
interface ConsoleApi {
    @Headers(CEREMONY)
    @POST("admin/auth/browser-context")
    suspend fun context(@Body body: BrowserContextRead): BrowserContextOut

    @Headers(CEREMONY)
    @POST("admin/auth/browser-context")
    suspend fun context(@Body body: BrowserContextBegin): BrowserContextOut

    @Headers(CEREMONY)
    @POST("admin/auth/phone/pair/options")
    suspend fun pairOptions(@Body body: AdminPhonePairOptionsRequest): AdminChallengeOut

    @Headers(CEREMONY)
    @POST("admin/auth/phone/pair/complete")
    suspend fun pairComplete(@Body body: AdminPasskeyCompleteRequest)

    @Headers(CEREMONY)
    @POST("admin/auth/phone/options")
    suspend fun signinOptions(@Body body: AdminPhoneSigninRequest): AdminChallengeOut

    @Headers(CEREMONY)
    @POST("admin/auth/factor/complete")
    suspend fun signinComplete(@Body body: AdminFactorAnswerRequest): BrowserSessionOut

    @Headers(CEREMONY)
    @POST("admin/auth/logout")
    suspend fun logout(@Body body: BrowserLogoutRequest)

    @GET("admin/auth/me")
    suspend fun me(): AdminAccountOut

    @GET("admin/auth/security-notices")
    suspend fun securityNotices(@Query("limit") limit: Int = 20): List<AdminSecurityNoticeOut>

    @GET("admin/stats")
    suspend fun stats(): AdminStats

    @Headers(CEREMONY)
    @POST("admin/auth/step-up/options")
    suspend fun stepUpOptions(@Body body: AdminStepUpOptionsRequest): AdminChallengeOut

    @Headers(CEREMONY)
    @POST("admin/auth/step-up/complete")
    suspend fun stepUpComplete(@Body body: AdminFactorAnswerRequest): AdminStepUpOut

    @GET("admin/auth/passkeys")
    suspend fun passkeys(): List<AdminPasskeyOut>

    @POST("admin/auth/password")
    suspend fun changePassword(@Body body: AdminPasswordChangeRequest, @Header(RECEIPT) receipt: String)

    @GET("admin/audit")
    suspend fun audit(
        @Query("limit") limit: Int,
        @Query("offset") offset: Int,
        @Query("action") action: String?,
    ): List<AuditEntryOut>

    @GET("admin/audit-retention")
    suspend fun auditRetention(): AuditRetentionOut

    @PUT("admin/audit-retention")
    suspend fun setAuditRetention(@Body body: AuditRetentionUpdate, @Header(RECEIPT) receipt: String): AuditRetentionOut

    @POST("admin/audit-retention/prune")
    suspend fun pruneAudit(@Header(RECEIPT) receipt: String): PruneResult

    @GET("admin/secops/health")
    suspend fun securityHealth(): SecopsHealthOut

    @GET("admin/secops/overview")
    suspend fun securityOverview(@Query("hours") hours: Int): SecopsOverviewOut

    @GET("admin/secops/posture")
    suspend fun securityPosture(): SecopsPostureOut

    @GET("admin/secops/activity")
    suspend fun securityActivity(@Query("hours") hours: Int): SecopsActivityOut

    @GET("admin/secops/events")
    suspend fun securityEvents(
        @Query("hours") hours: Int,
        @Query("kind") kind: String?,
        @Query("category") category: String?,
        @Query("route_class") routeClass: String?,
        @Query("limit") limit: Int,
        @Query("offset") offset: Int,
    ): SecopsEventListOut

    @GET("admin/secops/alerts")
    suspend fun alerts(
        @Query("state") state: String? = null,
        @Query("severity") severity: String? = null,
        @Query("category") category: String? = null,
        @Query("assignee") assignee: String? = null,
        @Query("limit") limit: Int,
        @Query("offset") offset: Int = 0,
    ): SecopsAlertListOut

    @GET("admin/secops/alerts/{alert_id}")
    suspend fun alert(@Path("alert_id") id: String): SecopsAlertDetailOut

    /** [receipt] only to close a high or critical alert, or to reopen one that names an account or a network. */
    @POST("admin/secops/alerts/{alert_id}/transition")
    suspend fun transitionAlert(
        @Path("alert_id") id: String,
        @Body body: SecopsAlertTransitionRequest,
        @Header(RECEIPT) receipt: String?,
    ): SecopsAlertDetailOut

    @GET("admin/secops/assignees")
    suspend fun assignees(): List<OperatorAssigneeOut>

    /** Audited: read it only when the operator opens an alert, never to refresh a list. */
    @GET("admin/secops/entities/{entity_type}/{entity_key}")
    suspend fun entity(
        @Path("entity_type") type: String,
        @Path("entity_key") key: String,
        @Query("alert_id") alertId: String,
        @Query("reveal_email") revealEmail: Boolean? = null,
    ): SecopsEntityOut

    @POST("admin/secops/entities/lookup")
    suspend fun lookUpEntity(@Body body: SecopsEntityLookupRequest, @Header(RECEIPT) receipt: String): SecopsEntityOut

    @GET("admin/secops/rules")
    suspend fun rules(): SecopsRuleListOut

    @GET("admin/secops/sensors")
    suspend fun sensors(): SecopsSensorListOut

    @POST("admin/secops/mutes")
    suspend fun createMute(@Body body: SecopsMuteRequest, @Header(RECEIPT) receipt: String): SecopsMuteOut

    @DELETE("admin/secops/mutes/{mute_id}")
    suspend fun endMute(@Path("mute_id") id: String, @Header(RECEIPT) receipt: String)

    @GET("admin/secops/blocks")
    suspend fun blocks(): SecopsBlockListOut

    @GET("admin/secops/blocks/preview")
    suspend fun blockPreview(@Query("level") level: String, @Query("network_key") networkKey: String): SecopsBlockPreviewOut

    @POST("admin/secops/blocks")
    suspend fun createBlock(@Body body: SecopsBlockRequest, @Header(RECEIPT) receipt: String): SecopsBlockOut

    @DELETE("admin/secops/blocks/{block_id}")
    suspend fun liftBlock(@Path("block_id") id: String, @Header(RECEIPT) receipt: String)

    @POST("admin/secops/respond/secure-account")
    suspend fun secureAccount(@Body body: SecopsSecureAccountRequest, @Header(RECEIPT) receipt: String): SecopsSecureAccountOut

    @POST("admin/secops/respond/revoke-token")
    suspend fun revokeToken(@Body body: SecopsRevokeTokenRequest, @Header(RECEIPT) receipt: String): SecopsRevokeTokenOut
}
