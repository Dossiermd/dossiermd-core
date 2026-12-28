package com.dossiermd.data

import android.app.Application
import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.health.HealthConnectManager
import com.dossiermd.ui.CHANGE_NOT_SAVED
import com.dossiermd.ui.PASSWORD_NOT_CHANGED
import com.dossiermd.ui.SECRET_KEY_UNCONFIRMED
import com.dossiermd.ui.SessionHarnessCleanupRule
import com.dossiermd.ui.changePasswordFailureMessage
import com.dossiermd.ui.outcomeUnknown
import com.dossiermd.ui.secretKeyFailureMessage
import com.dossiermd.ui.twofaDisableError
import com.dossiermd.ui.twofaEnableError
import com.google.gson.JsonObject
import com.google.gson.JsonParser
import java.io.IOException
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import okhttp3.mockwebserver.SocketPolicy
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config

/**
 * A password, two-factor or Secret Key change commits before it answers. When the answer is lost, the next refresh asks the
 * server what became of the change: the phone gets the session the change issued, or learns that
 * nothing changed. Neither may cost the session, the offline vault or the entries not yet sent.
 * TWIN: ios/DossierMDTests/PasswordChangeLostAnswerTests.swift.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = Application::class)
class PasswordChangeLostAnswerTest {
    @get:Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val tmp = TemporaryFolder()
    private val ctx: Application = RuntimeEnvironment.getApplication()
    private val server = MockWebServer()
    private val base get() = server.url("/").toString()
    private val changes = CopyOnWriteArrayList<JsonObject>()
    private val refreshes = CopyOnWriteArrayList<JsonObject>()
    private val signOuts = CopyOnWriteArrayList<String>()
    private var refusals = 0
    private var onChange: () -> MockResponse = { lost() }
    private var onRefresh: (JsonObject) -> MockResponse = { lost() }
    private lateinit var tokens: TokenStore
    private lateinit var repo: DossierMDRepository

    private fun json(code: Int, body: String) =
        MockResponse().setResponseCode(code).setHeader("Content-Type", "application/json").setBody(body)
    private fun lost() = MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST)
    private fun revoked() = json(401, """{"detail":{"code":"revoked","message":"Please sign in again."}}""")
    private fun answer(generation: Long, sid: String = NativeRefreshFixtures.SID) =
        json(200, com.google.gson.Gson().toJson(NativeRefreshFixtures.pair(generation, sid)))
    private fun issued() = answer(0, NativeRefreshFixtures.OTHER_SID)

    private fun start() {
        com.dossiermd.ui.resetOpaqueSignIn()
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                fun body() = JsonParser.parseString(request.body.readUtf8()).asJsonObject
                return when (request.path) {
                    "/$CHANGE_PASSWORD_PATH", "/auth/2fa/enable", "/auth/2fa/disable", "/auth/strict-tno" -> { changes.add(body()); onChange() }
                    "/auth/refresh" -> body().let { refreshes.add(it); onRefresh(it) }
                    "/auth/logout" -> { signOuts.add(request.getHeader("Authorization").orEmpty()); MockResponse().setResponseCode(204) }
                    else -> json(404, """{"detail":"Not Found"}""")
                }
            }
        }
        tokens = store()
        val clients = Network.build(tokens, base)
        val service = clients.service
        repo = DossierMDRepository(service, tokens, HealthConnectManager(ctx),
            vault = OfflineVault(tmp.newFolder()) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }
                .apply { setActiveScope("user-1", "fam-1") },
            refreshClients = clients).also { SessionHarnessCleanupRule.own(it) }
        NativeRefreshFixtures.observeRefusal(tokens) { refusals++ }
        runBlocking {
            tokens.save(NativeRefreshFixtures.pair())
            requireNotNull(repo.offlineQueue()).enqueue(OfflineQueue.PendingWrite(
                idempotencyKey = "unsent", kind = "measurement", familyId = "fam-1", pathSuffix = "measurements",
                bodyJson = "{}", capturedAtEpochMs = 1_788_851_100_000L))
        }
    }
    private fun store() = TokenStore(ctx, apiBase = { base })
    private fun change(): Throwable? = runCatching {
        runBlocking { repo.changePasswordForTest() }
    }.exceptionOrNull()
    private fun JsonObject.changeId(): String? = get("change_id")?.asString
    private fun assertNothingLost() {
        assertEquals("the phone signed out", 0, refusals)
        assertNotNull(tokens.refreshOwner())
        assertEquals("the unsent entry was lost", 1, runBlocking { repo.offlineQueue()!!.snapshot().size })
    }

    @After fun teardown() {
        sessionHarnessCleanup.close()
        runBlocking { tokens.clear() }
        server.shutdown()
    }

    @Test fun aLostAnswerEndsSignedInWithTheIssuedSession() {
        start()
        val shapes = listOf<() -> MockResponse>(::lost, ::revoked, { json(500, """{"detail":"Internal Server Error"}""") },
            { MockResponse().setResponseCode(200).setHeader("Content-Type", "text/html").setBody("<html></html>") })
        for (shape in shapes) {
            changes.clear(); refreshes.clear()
            runBlocking { tokens.save(NativeRefreshFixtures.pair()) }
            onChange = shape
            // Like the server: without the ID, the replaced session is refused.
            onRefresh = { if (it.changeId() == changes.lastOrNull()?.changeId()) issued() else revoked() }
            assertNull(change())
            assertNotNull(changes.last().changeId())
            assertNotEquals(refreshes.last().changeId(), refreshes.last()["request_id"].asString)
            assertEquals(NativeRefreshFixtures.OTHER_SID, tokens.refreshOwner()?.sessionId)
            assertNull(tokens.pendingChange())
            assertFalse(tokens.hasPendingRefresh())
            assertNothingLost()
        }
    }

    @Test fun aChangeThatNeverArrivedSaysSo() {
        start()
        onRefresh = { answer(8) }
        val error = requireNotNull(change())
        assertTrue("got $error", error is ChangeNotSaved)
        assertFalse(outcomeUnknown(error))
        assertEquals(PASSWORD_NOT_CHANGED, changePasswordFailureMessage(error))
        assertEquals(NativeRefreshFixtures.SID, tokens.refreshOwner()?.sessionId)
        assertNull(tokens.pendingChange())
        assertNothingLost()
    }

    @Test fun anUnreachableServerIsAskedAgainAfterARestart() {
        start()
        val error = requireNotNull(change())
        assertTrue(outcomeUnknown(error))
        val id = changes.single().changeId()
        assertEquals(id, tokens.pendingChange())
        assertNothingLost()

        val reopened = store()
        assertEquals(id, reopened.pendingChange())
        val owner = requireNotNull(reopened.refreshOwner())
        val asked = runBlocking { reopened.prepareRefresh(owner) }!!.request
        assertEquals(id, asked.change_id)
        assertTrue(runBlocking { reopened.saveRefreshed(owner, NativeRefreshFixtures.pair(0, NativeRefreshFixtures.OTHER_SID), asked.change_id) })
        assertNull(reopened.pendingChange())
    }

    @Test fun aPinLockedPhoneRecoversAfterTheNextUnlock() {
        start()
        runBlocking { NativeRefreshFixtures.armPinSession(tokens, NativeRefreshFixtures.pair()) }
        requireNotNull(change())
        runBlocking { NativeRefreshFixtures.unlockPinSession(tokens) }
        assertEquals(changes.single().changeId(), tokens.pendingChange())
        onRefresh = { if (it.changeId() == changes.single().changeId()) issued() else revoked() }
        assertEquals(DossierMDRepository.RefreshOutcome.OK, runBlocking { repo.refreshAccess(20_000) })
        assertEquals(NativeRefreshFixtures.OTHER_SID, tokens.refreshOwner()?.sessionId)
        assertNothingLost()
    }

    /** The app lock drops the session from memory while the change is on the wire, so its answer can't
     *  be stored. The refresh after the unlock settles it, whichever lands first and whether or not the
     *  change went through. */
    @Test fun aLockWhileTheAnswerIsOnItsWayLosesNothing() {
        start()
        for (committed in listOf(true, false)) for (unlockFirst in listOf(true, false)) {
            val name = "committed=$committed unlockFirst=$unlockFirst"
            changes.clear(); refreshes.clear()
            runBlocking { NativeRefreshFixtures.armPinSession(tokens, NativeRefreshFixtures.pair()) }
            val arrived = CountDownLatch(1)
            val release = CountDownLatch(1)
            onChange = { arrived.countDown(); release.await(10, TimeUnit.SECONDS); if (committed) issued() else lost() }
            onRefresh = {
                if (!committed) answer(8) else if (it.changeId() == changes.last().changeId()) issued() else revoked()
            }
            runBlocking {
                val changing = async(Dispatchers.IO) { change() }
                assertTrue(name, arrived.await(10, TimeUnit.SECONDS))
                tokens.clearMemory()
                if (unlockFirst) NativeRefreshFixtures.unlockPinSession(tokens)
                release.countDown()
                changing.await()
                if (!unlockFirst) {
                    assertTrue("$name: asked while locked", refreshes.isEmpty())
                    NativeRefreshFixtures.unlockPinSession(tokens)
                }
                if (tokens.pendingChange() != null) {
                    assertEquals(name, DossierMDRepository.RefreshOutcome.OK, repo.refreshAccess(20_000))
                }
            }
            // OkHttp may send a request again after a dropped connection: always the same change.
            assertEquals(name, 1, changes.map { it.changeId() }.distinct().size)
            assertEquals(name, changes.last().changeId(), refreshes.last().changeId())
            assertEquals(name, if (committed) NativeRefreshFixtures.OTHER_SID else NativeRefreshFixtures.SID,
                tokens.refreshOwner()?.sessionId)
            assertNull(name, tokens.pendingChange())
            assertNothingLost()
        }
    }

    /** A refresh during the change goes without the ID (asking would rule the change out), and its
     *  refusal says nothing: the change may have gone through. */
    @Test fun aRefreshDuringTheChangeNeverAsksAndNeverSignsOut() {
        start()
        val arrived = CountDownLatch(1)
        val release = CountDownLatch(1)
        onChange = { arrived.countDown(); release.await(10, TimeUnit.SECONDS); lost() }
        onRefresh = { if (it.changeId() != null) issued() else revoked() }
        runBlocking {
            val changing = async(Dispatchers.IO) { change() }
            assertTrue(arrived.await(10, TimeUnit.SECONDS))
            val during = tokens.refreshSession(requireNotNull(tokens.refreshOwner()))
            assertEquals(TokenStore.RefreshResult.Unreachable, during)
            assertNull(refreshes.single().changeId())
            release.countDown()
            assertNull(changing.await())
        }
        assertEquals(NativeRefreshFixtures.OTHER_SID, tokens.refreshOwner()?.sessionId)
        assertNothingLost()
    }

    /** An ordinary rotation that lands during the change keeps the change pending. */
    @Test fun aRotationDuringTheChangeKeepsTheChangePending() {
        start()
        val owner = requireNotNull(tokens.refreshOwner())
        tokens.beginCredentialChange(owner)
        val id = runBlocking { tokens.beginChange(owner) }
        assertNull(runBlocking { tokens.prepareRefresh(owner) }!!.request.change_id)
        assertTrue(runBlocking { tokens.saveRefreshed(owner, NativeRefreshFixtures.pair(8)) })
        assertEquals(id, tokens.pendingChange())
        tokens.endCredentialChange(owner, false)
        assertEquals(id, runBlocking { tokens.prepareRefresh(requireNotNull(tokens.refreshOwner())) }!!.request.change_id)
    }

    /** Only a refresh that asked about the change may bring another session. */
    @Test fun anotherSessionIsRefusedWithoutAPendingChange() {
        start()
        val owner = requireNotNull(tokens.refreshOwner())
        for (changeId in listOf(null, NativeRefreshFixtures.RID)) {
            val saved = runCatching { runBlocking {
                tokens.saveRefreshed(owner, NativeRefreshFixtures.pair(0, NativeRefreshFixtures.OTHER_SID), changeId)
            } }
            assertTrue(saved.exceptionOrNull() is IOException)
        }
        assertEquals(NativeRefreshFixtures.SID, tokens.refreshOwner()?.sessionId)
    }

    @Test fun aRefusedChangeAsksNothing() {
        start()
        onChange = { json(403, """{"detail":"current password is incorrect"}""") }
        assertTrue(change() is retrofit2.HttpException)
        assertNull(tokens.pendingChange())
        assertTrue(refreshes.isEmpty())
        assertNothingLost()
    }

    @Test fun anEarlierChangeIsSettledBeforeTheNextOne() {
        start()
        requireNotNull(change())
        // Still unreachable: a second change would replace the ID the first one needs.
        assertTrue(outcomeUnknown(requireNotNull(change())))
        assertEquals(1, changes.size)
        assertEquals(changes[0].changeId(), tokens.pendingChange())
        assertNothingLost()
        onRefresh = { answer(8) }
        onChange = { issued() }
        assertNull(change())
        assertEquals(changes[0].changeId(), refreshes.last().changeId())
        assertNotEquals(changes[0].changeId(), changes[1].changeId())
        assertEquals(NativeRefreshFixtures.OTHER_SID, tokens.refreshOwner()?.sessionId)
    }

    // Bodies as they go out: the password itself is already proven (OpaquePasswordProofTest).
    /** Every other change that replaces the session, and the answer the server gives to it. */
    private val otherChanges = mapOf<String, Pair<suspend () -> Any?, String>>(
        "enable" to (suspend { repo.twofaEnable(TwoFAEnableRequest("123456", "")) } to
            """{"recovery_codes":["rc-one"],"recovery_generation":"g2","session":%s}"""),
        "disable" to (suspend { repo.twofaDisable(TwoFACodeRequest("123456", current_password = "")) } to """{"session":%s}"""),
        "secret key" to (suspend { repo.activateSecretKey(StrictTnoIn("fam-1", opaque_record = "record")) } to
            """{"family_id":"fam-1","strict_tno":false,"recovery_escrow_active":true,"has_secret_key":true,"tokens":%s}"""),
    )

    @Test fun everyOtherChangeRecoversOrSaysItWasNotSaved() {
        start()
        for ((name, entry) in otherChanges) {
            val (send, body) = entry
            changes.clear(); refreshes.clear()
            runBlocking { tokens.save(NativeRefreshFixtures.pair()) }
            onChange = { lost() }
            onRefresh = { if (it.changeId() == changes.last().changeId()) issued() else revoked() }
            val recovered = runBlocking { send() }
            if (name == "enable") assertNull("the codes went with the answer", recovered)
            assertNotNull(name, changes.last().changeId())
            assertEquals(name, NativeRefreshFixtures.OTHER_SID, tokens.refreshOwner()?.sessionId)
            assertNull(name, tokens.pendingChange())

            runBlocking { tokens.save(NativeRefreshFixtures.pair()) }
            onRefresh = { answer(8) }
            val error = requireNotNull(runCatching { runBlocking { send() } }.exceptionOrNull()) { name }
            assertTrue("$name got $error", error is ChangeNotSaved)
            assertEquals(CHANGE_NOT_SAVED, error.message)
            assertFalse(outcomeUnknown(error))
            assertEquals(CHANGE_NOT_SAVED, twofaEnableError(error))
            assertEquals(CHANGE_NOT_SAVED, twofaDisableError(error))
            assertEquals(CHANGE_NOT_SAVED, secretKeyFailureMessage(error, sent = true))
            assertEquals(name, NativeRefreshFixtures.SID, tokens.refreshOwner()?.sessionId)

            val pair = com.google.gson.Gson().toJson(NativeRefreshFixtures.pair(0, NativeRefreshFixtures.OTHER_SID))
            onChange = { json(200, body.format(pair)) }
            refreshes.clear()
            runBlocking { send() }
            assertTrue("$name asked after an answer", refreshes.isEmpty())
            assertEquals(name, NativeRefreshFixtures.OTHER_SID, tokens.refreshOwner()?.sessionId)
            assertNull(name, tokens.pendingChange())
            assertNothingLost()
        }
    }

    /** One pending slot for every kind: an unsettled password change holds back a factor change. */
    /** The session a committed change replaced answers 401: never "check your password". */
    @Test fun anUnsettled401IsUnconfirmedNotARefusal() {
        start()
        onChange = { revoked() }
        val error = requireNotNull(runCatching { runBlocking { otherChanges.getValue("secret key").first() } }.exceptionOrNull())
        assertEquals(SECRET_KEY_UNCONFIRMED, secretKeyFailureMessage(error, sent = true))
        assertNotNull(tokens.pendingChange())
        assertNothingLost()
    }

    @Test fun anUnsettledPasswordChangeIsSettledBeforeAFactorChange() {
        start()
        requireNotNull(change())
        val id = tokens.pendingChange()
        assertNotNull(runCatching { runBlocking { repo.twofaEnable(TwoFAEnableRequest("123456", "")) } }.exceptionOrNull())
        assertEquals(SECRET_KEY_UNCONFIRMED, secretKeyFailureMessage(IOException(), sent = true))
        assertNotEquals(SECRET_KEY_UNCONFIRMED, secretKeyFailureMessage(IOException(), sent = false))
        assertEquals("nothing else was sent", 1, changes.size)
        assertEquals(id, tokens.pendingChange())
        assertNothingLost()
    }

    /** The replaced session is already over: only its replacement can still be revoked. */
    @Test fun signingOutEndsTheSessionALostChangeIssued() {
        start()
        requireNotNull(change())
        onRefresh = { if (it.changeId() == changes.single().changeId()) issued() else revoked() }
        runBlocking { repo.logout() }
        val issued = NativeRefreshFixtures.pair(0, NativeRefreshFixtures.OTHER_SID)
        assertEquals(listOf("Bearer ${issued.access_token}"), signOuts)
        assertNull(tokens.refreshOwner())
    }

    /** A record that cannot be written sends nothing: a lost answer could not be settled. */
    @Test fun aFailedWriteSendsNothing() {
        start()
        var fail = false
        val failing = TokenStore(ctx, apiBase = { base }, beforeCredentialWrite = { if (fail) throw IOException("fixture") })
        val other = DossierMDRepository(Network.build(failing, base).service, failing, HealthConnectManager(ctx),
            refreshClients = Network.build(failing, base)).also { SessionHarnessCleanupRule.own(it) }
        runBlocking { failing.save(NativeRefreshFixtures.pair()) }
        fail = true
        assertNotNull(runCatching { runBlocking { other.changePasswordForTest() } }.exceptionOrNull())
        fail = false
        assertTrue(changes.isEmpty())
    }
}
