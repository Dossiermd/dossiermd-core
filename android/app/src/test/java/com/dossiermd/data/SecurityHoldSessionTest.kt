package com.dossiermd.data

import android.app.Application
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
import com.dossiermd.ui.FAMILY_ID
import com.dossiermd.ui.FakeApi
import com.dossiermd.ui.OfflineState
import com.dossiermd.ui.securityHoldMessage
import com.dossiermd.ui.testSession
import com.google.gson.Gson
import kotlinx.coroutines.runBlocking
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
import javax.crypto.spec.SecretKeySpec

/**
 * A held change on a new device is DossierMD's own JSON 403, the exact shape
 * that ends a session on `/auth/refresh`. Every held route must leave the session, the tokens, the
 * offline vault and the queue exactly as they were, and say `detail.message`.
 * TWIN: ios/DossierMDTests/SecurityHoldSessionTests.swift.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = Application::class)
class SecurityHoldSessionTest {
    @get:Rule val tmp = TemporaryFolder()
    private val key = SecretKeySpec(ByteArray(32) { (it * 3).toByte() }, "AES")
    private val hold = """{"detail":{"code":"security_hold","message":"For your safety, this change is available 42 minutes after signing in on a new device.","retry_after_seconds":2520}}"""
    private val message = "For your safety, this change is available 42 minutes after signing in on a new device."
    private val entry = OfflineQueue.PendingWrite(
        idempotencyKey = "held-key-1", kind = "measurement", familyId = FAMILY_ID, pathSuffix = "measurements",
        bodyJson = """{"member_id":"mem-1","metric_type":"weight","value":71}""",
        capturedAtEpochMs = 1_788_851_100_000L,
    )
    private lateinit var api: FakeApi
    private lateinit var vault: OfflineVault
    private lateinit var repo: DossierMDRepository

    @Before fun setup() {
        com.dossiermd.ui.resetOpaqueSignIn()
        OfflineState.markOnline()
        api = FakeApi()
            .onMethod("auth/change-email", "POST", hold, 403)
            .onMethod("auth/2fa/setup", "POST", hold, 403)
            .onMethod("auth/2fa/disable", "POST", hold, 403)
            .onMethod("auth/2fa/enable", "POST", hold, 403)
            .onMethod("me/api-tokens", "POST", hold, 403)
            .onMethod("units/$FAMILY_ID/recovery-phrase", "POST", hold, 403)
        vault = OfflineVault(tmp.root) { key }
        repo = api.authenticatedRepository(vault)
        runBlocking { repo.tokens.save(TokenPair("access-1", "refresh-1")) }
        vault.setActiveScope("user-1", FAMILY_ID)
        vault.write("user-1", FAMILY_ID, VaultDatasets.ME, Gson().toJson(testSession().me))
        runBlocking { vault.queue("user-1").enqueue(entry) }
    }

    @After fun teardown() {
        OfflineState.markOnline()
        if (::api.isInitialized) api.stop()
    }

    private fun assertNothingEnded() = runBlocking {
        assertEquals("access-1", repo.tokens.accessToken())
        assertNotNull(repo.tokens.refreshOwner())
        assertTrue(vault.read("user-1", FAMILY_ID, VaultDatasets.ME) != null)
        assertEquals(listOf("held-key-1"), vault.queue("user-1").snapshot().map { it.idempotencyKey })
        assertFalse(OfflineState.offline)
    }

    private fun held(call: suspend () -> Unit) {
        val failure = runBlocking { runCatching { call() }.exceptionOrNull() }
        assertNotNull(failure)
        assertEquals(message, securityHoldMessage(failure))
        assertTrue(OfflinePolicy.isSecurityHold(failure))
        assertFalse("a hold is about the change, not the session", OfflinePolicy.isSessionRejected(failure))
        assertFalse("DossierMD answered: nothing queues and no vault answers", OfflinePolicy.isUnreachable(failure))
        assertNothingEnded()
    }

    // Bodies as they go out: the password itself is already proven (OpaquePasswordProofTest).
    @Test fun everyHeldRouteLeavesTheSessionVaultAndQueueAlone() {
        held { val r = repo.api.changeEmail(ChangeEmailRequest("new@example.test", "")); if (!r.isSuccessful) throw retrofit2.HttpException(r) }
        held { repo.twofaSetup(TwoFASetupRequest(current_password = "")) }
        held { repo.twofaDisable(TwoFACodeRequest("123456", current_password = "")) }
        // The recovery-code reissue: 2fa/enable on an account that already has TOTP.
        held { repo.twofaEnable(TwoFAEnableRequest("123456", "")) }
        held { repo.api.createApiToken(ApiTokenCreate("Dashboard", "")) }
        held { repo.api.reissueRecoveryPhrase(FAMILY_ID, RecoveryReissueRequest("")) }
    }
}
