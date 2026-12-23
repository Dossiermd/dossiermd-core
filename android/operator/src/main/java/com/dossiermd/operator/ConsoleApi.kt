package com.dossiermd.operator

import retrofit2.http.Body
import retrofit2.http.DELETE
import retrofit2.http.GET
import retrofit2.http.Header
import retrofit2.http.Headers
import retrofit2.http.PATCH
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

    @GET("admin/users")
    suspend fun users(@Query("q") q: String?): List<AdminUserOut>

    @PATCH("admin/users/{user_id}")
    suspend fun updateUser(
        @Path("user_id") id: String,
        @Body body: AdminUserUpdate,
        @Header(RECEIPT) receipt: String,
    ): AdminUserOut

    @POST("admin/users/{user_id}/erase")
    suspend fun eraseUser(
        @Path("user_id") id: String,
        @Body body: AdminEraseRequest,
        @Header(RECEIPT) receipt: String,
    ): AdminEraseOut

    @GET("admin/ownerless-families")
    suspend fun ownerlessFamilies(@Query("limit") limit: Int, @Query("offset") offset: Int): List<AdminOwnerlessFamilyOut>

    @POST("admin/families/{family_id}/memberships/{membership_id}/owner")
    suspend fun assignOwner(
        @Path("family_id") familyId: String,
        @Path("membership_id") membershipId: String,
        @Header(RECEIPT) receipt: String,
    ): AdminOwnerAssignedOut

    @GET("admin/erasure-requests")
    suspend fun erasures(@Query("status") status: String = "stuck"): List<AdminErasureOut>

    @POST("admin/erasure-requests/{request_id}/retry")
    suspend fun retryErasure(@Path("request_id") id: String, @Header(RECEIPT) receipt: String): AdminErasureOut

    @GET("admin/admins")
    suspend fun admins(): List<AdminAccountOut>

    @POST("admin/admins")
    suspend fun createAdmin(@Body body: AdminAccountCreate, @Header(RECEIPT) receipt: String): AdminAccountOut

    @PATCH("admin/admins/{admin_id}")
    suspend fun updateAdmin(
        @Path("admin_id") id: String,
        @Body body: AdminAccountUpdate,
        @Header(RECEIPT) receipt: String,
    ): AdminAccountOut

    @DELETE("admin/admins/{admin_id}")
    suspend fun deleteAdmin(@Path("admin_id") id: String, @Header(RECEIPT) receipt: String)

    @POST("admin/admins/{admin_id}/factor-reset")
    suspend fun resetAdminFactor(@Path("admin_id") id: String, @Header(RECEIPT) receipt: String)

    @GET("admin/feature-flags")
    suspend fun flags(): List<FeatureFlagOut>

    @POST("admin/feature-flags")
    suspend fun createFlag(@Body body: FeatureFlagCreate, @Header(RECEIPT) receipt: String): FeatureFlagOut

    /** [receipt] only when who gets the flag changes. */
    @PATCH("admin/feature-flags/{flag_id}")
    suspend fun updateFlag(
        @Path("flag_id") id: String,
        @Body body: FeatureFlagUpdate,
        @Header(RECEIPT) receipt: String?,
    ): FeatureFlagOut

    @DELETE("admin/feature-flags/{flag_id}")
    suspend fun deleteFlag(@Path("flag_id") id: String, @Header(RECEIPT) receipt: String)

    @GET("admin/integrations")
    suspend fun integrations(): List<IntegrationAdminOut>

    @PUT("admin/integrations/{key}")
    suspend fun updateIntegration(
        @Path("key") key: String,
        @Body body: IntegrationAdminUpdate,
        @Header(RECEIPT) receipt: String,
    ): IntegrationAdminOut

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

    @GET("admin/observability")
    suspend fun observability(): LiveObservability

    @GET("admin/observability/history")
    suspend fun observabilityHistory(@Query("hours") hours: Int): List<HistoryPoint>

    @GET("admin/observability/growth")
    suspend fun observabilityGrowth(@Query("days") days: Int): GrowthOut

    @GET("admin/api-usage")
    suspend fun apiUsage(@Query("days") days: Int): AdminApiUsageOut

    @GET("admin/observability/email-in")
    suspend fun emailInHealth(): InboundHealthOut

    @GET("admin/food-sources")
    suspend fun foodSources(): List<FoodSourceStatusOut>

    @POST("admin/food-sources/{source}/import")
    suspend fun importFood(@Path("source") source: String, @Body body: FoodImportRequest, @Header(RECEIPT) receipt: String)

    @POST("admin/food-sources/{source}/sync")
    suspend fun syncFood(@Path("source") source: String)

    @GET("admin/code-sources")
    suspend fun codeSources(): List<FoodSourceStatusOut>

    @POST("admin/code-sources/{source}/import")
    suspend fun importCode(@Path("source") source: String, @Body body: FoodImportRequest, @Header(RECEIPT) receipt: String)

    @GET("admin/supplement-sources")
    suspend fun supplementSources(): List<FoodSourceStatusOut>

    @POST("admin/supplement-sources/{source}/import")
    suspend fun importSupplement(@Path("source") source: String, @Body body: FoodImportRequest, @Header(RECEIPT) receipt: String)

    @GET("admin/ai-settings")
    suspend fun aiSettings(): AISettingsOut

    @PUT("admin/ai-settings")
    suspend fun setAiSettings(@Body body: AISettingsUpdate, @Header(RECEIPT) receipt: String): AISettingsOut

    /** Asks the AI service to try [body], which need not be saved. */
    @POST("admin/ai-settings/test")
    suspend fun testAiSettings(@Body body: AISettingsUpdate, @Header(RECEIPT) receipt: String): AITestResult
}
