package com.dossiermd.ui

import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.CredentialLoadState
import com.dossiermd.data.TokenStore
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.Description
import org.junit.runner.RunWith
import org.junit.runners.model.Statement
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.shadows.ShadowLooper

/** The signed-in screen fixture must not become the next test's cold-start session. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class ScreenHarnessSessionTest {
    @get:Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private val apis = mutableListOf<FakeApi>()

    @After fun teardown() { apis.forEach(FakeApi::stop) }

    private fun api() = FakeApi().strict().also { apis += it }

    private fun fixture(body: () -> Unit) {
        SessionHarnessCleanupRule().apply(object : Statement() {
            override fun evaluate() = body()
        }, Description.createTestDescription(javaClass, "signed-in fixture")).evaluate()
    }

    @Test fun signedInFixtureCleanupLeavesTheNextRawRestoreTokenless() {
        val first = api()
        val repo = first.repository()
        lateinit var vm: MainViewModel
        fixture {
            vm = compose.loggedInTestViewModel(repo)
            assertTrue(runBlocking { TokenStore(RuntimeEnvironment.getApplication(), apiBase = { first.baseUrl }).loadCredentials() } is CredentialLoadState.Present)
            assertTrue(vm.auth is AuthState.LoggedIn)
        }
        assertEquals(CredentialLoadState.Absent, runBlocking { repo.tokens.credentialState() })
        assertEquals(CredentialLoadState.Absent, runBlocking { TokenStore(RuntimeEnvironment.getApplication(), apiBase = { first.baseUrl }).loadCredentials() })
        val next = api()
        val nextVm = testViewModel(next.repository())
        compose.waitUntil(5_000) { ShadowLooper.idleMainLooper(); nextVm.auth == AuthState.LoggedOut }
        assertTrue(first.requests.isEmpty())
        assertTrue(next.requests.isEmpty())
        first.assertNoUnmatchedRequests()
        next.assertNoUnmatchedRequests()
    }

    @Test fun failedScreenAssertionStillClearsTheDurableFixture() {
        val server = api()
        val failure = AssertionError("Synthetic screen assertion")
        val caught = runCatching {
            fixture {
                compose.loggedInTestViewModel(server.repository())
                throw failure
            }
        }.exceptionOrNull()
        assertSame(failure, caught)
        assertEquals(CredentialLoadState.Absent, runBlocking { TokenStore(RuntimeEnvironment.getApplication(), apiBase = { server.baseUrl }).loadCredentials() })
        assertTrue(server.requests.isEmpty())
        server.assertNoUnmatchedRequests()
    }

    @Test fun unexpectedMeIsStillAnUnmatchedRequest() {
        val server = api()
        val response = runCatching { runBlocking { server.service().me() } }.exceptionOrNull()
        assertTrue(response is retrofit2.HttpException && response.code() == 501)
        assertEquals(listOf("GET me"), server.unmatchedRequests.toList())
        val failure = runCatching { server.assertNoUnmatchedRequests() }.exceptionOrNull()
        assertTrue(failure is AssertionError)
    }

    @Test fun standaloneCaptureFixtureHasDurableCredentialsAndDefaultRepositoryStaysTokenless() {
        val server = api()
        fixture {
            val repo = server.signedInRepository()
            assertTrue(runBlocking { repo.tokens.credentialState() } is CredentialLoadState.Present)
            assertTrue(runBlocking { repo.prepareQueuedSend() })
            val reopened = TokenStore(RuntimeEnvironment.getApplication(), apiBase = { server.baseUrl })
            assertTrue(runBlocking { reopened.loadCredentials() } is CredentialLoadState.Present)
        }
        val raw = server.repository()
        assertEquals(CredentialLoadState.Absent, runBlocking { raw.tokens.credentialState() })
        assertTrue(!runBlocking { raw.prepareQueuedSend() })
        assertTrue(server.requests.isEmpty())
        server.assertNoUnmatchedRequests()
    }
}
