package com.dossiermd.operator

import retrofit2.http.Body
import retrofit2.http.GET
import retrofit2.http.Headers
import retrofit2.http.POST
import retrofit2.http.Query

/** Marks a request that belongs to a sign-in or a sign-out; [Console] adds the rest of its proof. */
private const val CEREMONY = "X-Session-Transport: browser"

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
}
