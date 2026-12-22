package com.dossiermd.data

import android.app.Application
import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.health.HealthConnectManager
import com.dossiermd.ui.PASSWORD_NOT_CHANGED
import com.dossiermd.ui.SessionHarnessCleanupRule
import com.dossiermd.ui.changePasswordFailureMessage
import com.dossiermd.ui.outcomeUnknown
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
 * A password change commits before it answers. When the answer is lost, the next refresh asks the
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
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                fun body() = JsonParser.parseString(request.body.readUtf8()).asJsonObject
                return when (request.path) {
                    "/auth/change-password" -> { changes.add(body()); onChange() }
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
        runBlocking { repo.changePassword(ChangePasswordRequest("the-current-one", "a-new-password-123")) }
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
            assertNull(tokens.pendingPasswordChange())
            assertFalse(tokens.hasPendingRefresh())
            assertNothingLost()
        }
    }

    @Test fun aChangeThatNeverArrivedSaysSo() {
        start()
        onRefresh = { answer(8) }
        val error = requireNotNull(change())
        assertTrue("got $error", error is PasswordNotChanged)
        assertFalse(outcomeUnknown(error))
        assertEquals(PASSWORD_NOT_CHANGED, changePasswordFailureMessage(error))
        assertEquals(NativeRefreshFixtures.SID, tokens.refreshOwner()?.sessionId)
        assertNull(tokens.pendingPasswordChange())
        assertNothingLost()
    }

    @Test fun anUnreachableServerIsAskedAgainAfterARestart() {
        start()
        val error = requireNotNull(change())
        assertTrue(outcomeUnknown(error))
        val id = changes.single().changeId()
        assertEquals(id, tokens.pendingPasswordChange())
        assertNothingLost()

        val reopened = store()
        assertEquals(id, reopened.pendingPasswordChange())
        val owner = requireNotNull(reopened.refreshOwner())
        val asked = runBlocking { reopened.prepareRefresh(owner) }!!.request
        assertEquals(id, asked.change_id)
        assertTrue(runBlocking { reopened.saveRefreshed(owner, NativeRefreshFixtures.pair(0, NativeRefreshFixtures.OTHER_SID), asked.change_id) })
        assertNull(reopened.pendingPasswordChange())
    }

    @Test fun aPinLockedPhoneRecoversAfterTheNextUnlock() {
        start()
        runBlocking { NativeRefreshFixtures.armPinSession(tokens, NativeRefreshFixtures.pair()) }
        requireNotNull(change())
        runBlocking { NativeRefreshFixtures.unlockPinSession(tokens) }
        assertEquals(changes.single().changeId(), tokens.pendingPasswordChange())
        onRefresh = { if (it.changeId() == changes.single().changeId()) issued() else revoked() }
        assertEquals(DossierMDRepository.RefreshOutcome.OK, runBlocking { repo.refreshAccess(20_000) })
        assertEquals(NativeRefreshFixtures.OTHER_SID, tokens.refreshOwner()?.sessionId)
        assertNothingLost()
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
        val id = runBlocking { tokens.beginPasswordChange(owner) }
        assertNull(runBlocking { tokens.prepareRefresh(owner) }!!.request.change_id)
        assertTrue(runBlocking { tokens.saveRefreshed(owner, NativeRefreshFixtures.pair(8)) })
        assertEquals(id, tokens.pendingPasswordChange())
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
        assertNull(tokens.pendingPasswordChange())
        assertTrue(refreshes.isEmpty())
        assertNothingLost()
    }

    @Test fun anEarlierChangeIsSettledBeforeTheNextOne() {
        start()
        requireNotNull(change())
        // Still unreachable: a second change would replace the ID the first one needs.
        assertTrue(outcomeUnknown(requireNotNull(change())))
        assertEquals(1, changes.size)
        assertEquals(changes[0].changeId(), tokens.pendingPasswordChange())
        assertNothingLost()
        onRefresh = { answer(8) }
        onChange = { issued() }
        assertNull(change())
        assertEquals(changes[0].changeId(), refreshes.last().changeId())
        assertNotEquals(changes[0].changeId(), changes[1].changeId())
        assertEquals(NativeRefreshFixtures.OTHER_SID, tokens.refreshOwner()?.sessionId)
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
        assertNotNull(runCatching { runBlocking { other.changePassword(ChangePasswordRequest("a", "b")) } }.exceptionOrNull())
        fail = false
        assertTrue(changes.isEmpty())
    }
}
