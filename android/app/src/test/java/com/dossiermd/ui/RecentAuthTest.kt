package com.dossiermd.ui

import com.dossiermd.data.*
import com.dossiermd.data.offline.OfflinePolicy
import com.google.gson.JsonParser
import kotlinx.coroutines.runBlocking
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.*
import org.junit.Test
import retrofit2.HttpException
import retrofit2.Response

@org.junit.runner.RunWith(org.robolectric.RobolectricTestRunner::class)
@org.robolectric.annotation.Config(sdk=[36],application=android.app.Application::class)
class RecentAuthTest {
    @Test fun recent_auth_refusal_never_becomes_session_rejection() {
        assertTrue(recentAuthRequired(428, "recent_auth_required", "bulk_egress"))
        assertTrue(shouldRetryRecentAuth(428, "recent_auth_required", "bulk_egress", 0, true))
        assertFalse(shouldRetryRecentAuth(428, "recent_auth_required", "bulk_egress", 1, true))
        assertFalse(shouldRetryRecentAuth(428, "recent_auth_required", "bulk_egress", 0, false))
        assertFalse(recentAuthRequired(400, "reauth_failed", "bulk_egress"))
        assertFalse(recentAuthRequired(428, "recent_auth_required", "account_close"))
        for (status in listOf(400,428,429,503)) {
            val e=HttpException(Response.error<Any>(status,"""{"detail":{"code":"recent_auth_required","purpose":"bulk_egress"}}""".toResponseBody("application/json".toMediaType())))
            assertFalse(OfflinePolicy.isApiRejection(e))
        }
    }
    @Test fun exactCopyAndRedactedReceipt() {
        val fixture=javaClass.getResourceAsStream("/recent_auth_v1.json")!!.bufferedReader().use { JsonParser.parseReader(it).asJsonObject }
        assertEquals(recentAuthCopy,fixture.entrySet().associate { it.key to it.value.asString })
        assertFalse(RecentAuthReceipt("sentinel",300.0,owner).toString().contains("sentinel"))
    }
    private val owner=RecentAuthOwner("user","family","https://server",1)
    @Test fun proactiveProofRetryCancellationAndOwnerFence() = runBlocking {
        var current=owner;var proofs=0;var calls=0;var now=0.0
        val controller=RecentAuthController({current},{now}) { proofs++;RecentAuthReceipt("token",now+300,current) }
        val action=RecentAuthAction.Backup("family")
        controller.run(action){_,_,valid->calls++;assertTrue(valid())}
        controller.run(action){_,_,_->calls++};assertEquals(1,proofs)
        controller.run(action){_,_,_->calls++;if(calls==3)throw recentAuthError()};assertEquals(2,proofs)
        try { controller.run(action){_,_,_->current=owner.copy(family_id="other")} ;fail() } catch (_: RecentAuthCancelled) {}
        val cancelled=RecentAuthController({owner},{now}) {null}
        try {cancelled.run(action){_,_,_->fail("no bulk request")};fail()} catch (_:RecentAuthCancelled){}
    }
    @Test fun publicationGenerationCannotRecreateFileAfterClear() {
        val before=LocalPhi.generation
        val context=org.robolectric.RuntimeEnvironment.getApplication()
        runBlocking {LocalPhi.clearAll(context)}
        assertFalse(LocalPhi.withGeneration(before){fail("stale publication")})
    }
    private fun recentAuthError()=HttpException(Response.error<Any>(428,"""{"detail":{"code":"recent_auth_required","purpose":"bulk_egress"}}""".toResponseBody("application/json".toMediaType())))
}
