package com.dossiermd.ui

import kotlinx.coroutines.runBlocking
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import retrofit2.HttpException

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class FakeApiStrictTest {
    @Test fun permissiveDefaultStillReturnsEmptySuccessAndTracksMissingFixture() = runBlocking {
        val api = FakeApi()
        try {
            assertTrue(api.service().members("fixture-family").isEmpty())
            assertEquals(listOf("GET families/fixture-family/members"), api.unmatchedRequests.toList())
        } finally { api.stop() }
    }
    @Test fun strictMissingRouteReturnsExplicitFailureAndAuditAssertionFails() = runBlocking {
        val api = FakeApi().strict()
        try {
            val error = try {
                api.service().members("fixture-family")
                throw AssertionError("Missing fixture must not look like an empty roster")
            } catch (error: HttpException) { error }
            assertEquals(501, error.code())
            assertTrue(error.response()!!.errorBody()!!.string().contains("Unmatched FakeApi request"))
            assertEquals(listOf("GET families/fixture-family/members"), api.unmatchedRequests.toList())
            val assertion = runCatching { api.assertNoUnmatchedRequests() }.exceptionOrNull()
            assertTrue(assertion is AssertionError)
            assertTrue(assertion!!.message.orEmpty().contains("GET families/fixture-family/members"))
        } finally { api.stop() }
    }
    @Test fun strictExplicitPathAndMethodOverrideKeepExistingPrecedence() = runBlocking {
        val path = "families/fixture-family/members"
        val api = FakeApi().strict().on(path, "[]")
            .onMethod(path, "GET", """[{"id":"member","display_name":"Configured"}]""")
        try {
            assertEquals("Configured", api.service().members("fixture-family").single().display_name)
            api.assertNoUnmatchedRequests()
        } finally { api.stop() }
    }
    @Test fun strictMethodMismatchIsMissingWithoutAnExplicitPathFallback() = runBlocking {
        val api = FakeApi().strict().onMethod("families/fixture-family/members", "POST", "[]")
        try {
            val error = runCatching { api.service().members("fixture-family") }.exceptionOrNull()
            assertEquals(501, (error as HttpException).code())
            assertEquals(listOf("GET families/fixture-family/members"), api.unmatchedRequests.toList())
        } finally { api.stop() }
    }
    @Test fun strictQueryMatchingRetainsUnrelatedQueryParameters() = runBlocking {
        val api = FakeApi().strict().onQuery("families/fixture-family/measurements", mapOf("member_id" to "member"), "[]")
        try {
            assertTrue(api.service().measurements("fixture-family", memberId = "member", limit = 7).isEmpty())
            api.assertNoUnmatchedRequests()
            val error = runCatching { api.service().measurements("fixture-family", memberId = "different") }.exceptionOrNull()
            assertEquals(501, (error as HttpException).code())
            assertEquals(listOf("GET families/fixture-family/measurements"), api.unmatchedRequests.toList())
        } finally { api.stop() }
    }
}
