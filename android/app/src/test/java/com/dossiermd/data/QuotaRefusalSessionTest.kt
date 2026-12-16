package com.dossiermd.data

import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
import com.dossiermd.ui.FAMILY_ID
import com.dossiermd.ui.FakeApi
import com.dossiermd.ui.OfflineState
import com.dossiermd.ui.friendlyWriteError
import com.dossiermd.ui.quotaMessage
import com.dossiermd.ui.testSession
import com.google.gson.Gson
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/**
 * Quota, family and person-churn refusals are CAPACITY, never authority. Answered through
 * the real bearer interceptor and refresh authenticator, a 409/413/429 must leave the tokens, the
 * active vault scope, a stored vault dataset and an unrelated queued write exactly as they were,
 * and must neither refresh nor end the session. TWIN: iOS QuotaMessagesTests session cases.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class QuotaRefusalSessionTest {
    @get:Rule val sessionHarnessCleanup = com.dossiermd.ui.SessionHarnessCleanupRule()
    @get:Rule val tmp = TemporaryFolder()

    private val key = SecretKeySpec(ByteArray(32) { (it * 5).toByte() }, "AES")
    private val me = testSession().me
    private lateinit var api: FakeApi
    private lateinit var vault: OfflineVault
    private lateinit var repo: DossierMDRepository
    private var sessionEndings = 0
    private val entry = OfflineQueue.PendingWrite(
        idempotencyKey = "quota-unrelated-1",
        kind = "measurement",
        familyId = FAMILY_ID,
        pathSuffix = "measurements",
        bodyJson = """{"member_id":"mem-1","metric_type":"weight","value":71}""",
        capturedAtEpochMs = 1_788_851_100_000L,
    )

    @Before fun setup() {
        OfflineState.markOnline()
        api = FakeApi()
        vault = OfflineVault(tmp.root) { key }
        repo = api.authenticatedRepository(vault)
        runBlocking { repo.tokens.save(TokenPair("access-1", "refresh-1")) }
        repo.tokens.onSessionEnding = { sessionEndings++ }
        vault.setActiveScope("user-1", FAMILY_ID)
        vault.write("user-1", FAMILY_ID, VaultDatasets.ME, Gson().toJson(me))
        runBlocking { vault.queue("user-1").enqueue(entry) }
    }

    @After fun teardown() {
        repo.tokens.onSessionEnding = null
        try { sessionHarnessCleanup.close() } finally {
            OfflineState.markOnline()
            if (::api.isInitialized) api.stop()
        }
    }

    private fun refusedWith(status: Int, code: String) {
        api.onMethodResponse("families/$FAMILY_ID/members", "POST") {
            MockResponse().setResponseCode(status).setHeader("Content-Type", "application/json")
                .apply { if (status == 429) setHeader("Retry-After", "3600") }
                .setBody("""{"detail":{"code":"$code","message":"${quotaMessage(status, code)}"}}""")
        }
        val error = runCatching {
            runBlocking { repo.rawApi.createMember(FAMILY_ID, FamilyMemberCreate(display_name = "Rose"), "quota-key-0001") }
        }.exceptionOrNull()
        val http = error as retrofit2.HttpException
        assertEquals(status, http.code())
        assertFalse("a quota refusal is never a session rejection", OfflinePolicy.isApiRejection(http))
        assertFalse("a quota refusal is an answer, not unreachable", OfflinePolicy.isUnreachable(http))
        assertNotNull(friendlyWriteError(http, "fallback").takeIf { it.startsWith(quotaMessage(status, code)!!) })

        assertEquals("access-1", repo.tokens.accessBlocking())
        assertEquals("refresh-1", repo.tokens.refreshBlocking())
        assertEquals(0, sessionEndings)
        assertFalse("no refresh was attempted", api.requests.any { it.contains("auth/refresh") })
        assertEquals("user-1" to FAMILY_ID, vault.activeScope())
        assertNotNull("the vaulted dataset is kept", vault.read("user-1", FAMILY_ID, VaultDatasets.ME))
        assertEquals(listOf(entry), runBlocking { OfflineQueue(tmp.root, { key }, "user-1").snapshot() })
        assertTrue(api.requests.contains("POST families/$FAMILY_ID/members"))
    }

    @Test fun aPersonLimitKeepsTheSession() = refusedWith(409, "member_limit_reached")
    @Test fun aLoginLimitKeepsTheSession() = refusedWith(409, "user_limit_reached")
    @Test fun aFamilyAlreadyExistsKeepsTheSession() = refusedWith(409, "family_already_exists")
    @Test fun aStorageLimitKeepsTheSession() = refusedWith(413, "storage_limit_reached")
    @Test fun theDailyPersonLimitKeepsTheSession() = refusedWith(429, "person_creation_limit")
}
