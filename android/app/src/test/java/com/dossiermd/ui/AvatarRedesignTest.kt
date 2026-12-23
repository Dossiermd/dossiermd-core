package com.dossiermd.ui

import androidx.compose.foundation.layout.Column
import androidx.compose.material3.Text
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.unit.dp
import com.dossiermd.data.ApiService
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.TokenStore
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.health.HealthConnectManager
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import org.robolectric.shadows.ShadowLooper
import retrofit2.Retrofit
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicReference

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class AvatarRedesignTest {
    @get:Rule val compose = createComposeRule()

    // The waits below drive the UI with `compose.waitForIdle()`, not `ShadowLooper.idleMainLooper()`.
    // A state write from the test thread (`shown`, `member`) reaches the composition only once
    // snapshot apply notifications are sent, and between `waitForIdle` calls the only sender is
    // Compose's process-global `GlobalSnapshotManager`, a coroutine on the main looper. An earlier
    // class in the same fork can leave it wedged (Robolectric drops the main looper's queue between
    // tests, and with it that coroutine's pending resume, so its `sent` flag never clears). The
    // write then never recomposed: B's avatar was never composed, a re-entered row never re-read,
    // and a wait on a counter ran out — while a negative wait ("nothing asked again") passed for
    // the wrong reason. `waitForIdle` sends the notifications itself.

    @Before fun online() = OfflineState.markOnline()
    @After fun resetOnline() {
        OfflineState.markOnline()
        OfflineState.nowMs = System::currentTimeMillis
    }

    @Test fun twoInitialsFitSmallAvatarAtLargeTextWhileNameScales() {
        compose.renderScreen(fontScale = 2f) {
            Column {
                GeneratedCircle("Maya West", 24.dp)
                Text("Maya West")
            }
        }
        compose.onNodeWithText("MW").assertIsDisplayed()
        val initialBounds = compose.onNodeWithText("MW").fetchSemanticsNode().boundsInRoot
        Assert.assertTrue(initialBounds.width < 24f)
        Assert.assertTrue(initialBounds.height < 24f)
        Assert.assertTrue(compose.onNodeWithText("Maya West").fetchSemanticsNode().boundsInRoot.height > 24f)
        compose.capture("avatar-large-initials")
    }

    /**
     * A photo that could not be read used to be re-requested every time
     * its row re-entered composition (a list scrolled back, a screen re-opened) — on a network that
     * is not answering, each one a request held open for as long as OkHttp's per-route timers allow
     * — and, because the read was keyed on the member alone, it was the one read on screen that did
     * NOT come back on the recovery sweep.
     */
    @Test fun aFailedAvatarRecoversOnTheNextSweepAndIsNotRefetchedPerRecomposition() {
        // The avatar caches are process-wide: an id no other test uses.
        val memberId = "avatar-sweep"
        val photo = "families/$FAMILY_ID/members/$memberId/photo"
        val api = FakeApi().on(photo, """{"detail":"unavailable"}""", statusCode = 503)
        // Frozen, so only the sweep can be what re-reads it — never the retry window running out.
        OfflineState.nowMs = { 1_000_000L }
        try {
            val repo = api.repository()
            val shown = mutableStateOf(true)
            val failures = java.util.concurrent.atomic.AtomicInteger()
            fun photoRequests() = api.requests.count { it == "GET $photo" }
            compose.renderScreen {
                if (shown.value) {
                    MemberAvatar(
                        repo, FAMILY_ID, memberId, "Maya West", hasPhoto = true, photoScanStatus = "clean",
                        onReadFailure = { failures.incrementAndGet() },
                    )
                }
            }
            compose.waitUntil(10_000) { ShadowLooper.idleMainLooper(); failures.get() == 1 }
            compose.onNodeWithText("MW").assertIsDisplayed()

            // Leave and re-enter composition, twice. Nothing has changed, so nothing is asked again.
            repeat(2) {
                compose.runOnIdle { shown.value = false }
                compose.runOnIdle { shown.value = true }
            }
            runCatching { compose.waitUntil(2_000) { compose.waitForIdle(); photoRequests() > 1 } }
            Assert.assertEquals("a failed avatar was re-requested on re-entry", 1, photoRequests())
            compose.onNodeWithText("MW").assertIsDisplayed()

            // A genuine return online is the sweep every mounted read answers — the avatar included.
            api.onBytes(photo, pngBytes())
            compose.runOnIdle {
                OfflineState.markOffline(null)
                OfflineState.markOnline()
            }
            compose.waitUntil(10_000) {
                ShadowLooper.idleMainLooper()
                compose.onAllNodesWithContentDescription("Maya West").fetchSemanticsNodes().isNotEmpty()
            }
            Assert.assertEquals("the sweep must re-read the failed avatar exactly once", 2, photoRequests())
        } finally {
            api.stop()
        }
    }

    /**
     * The photo endpoint is `@Streaming`, so its bytes are read AFTER the
     * suspend call returned — outside the reach of the call's own cancellation. A proxy that
     * trickles the body a byte at a time resets OkHttp's per-read timer on every byte and held the
     * avatar's read (and its connection) open for as long as it kept trickling.
     */
    @Test fun aTricklingAvatarGivesUpAtTheReadDeadline() {
        val server = MockWebServer()
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse = MockResponse()
                .setHeader("Content-Type", "image/png")
                .setBody(okio.Buffer().write(ByteArray(200)))
                // One byte every 2 s: ~400 s for the whole body, and never a 10 s silence.
                .throttleBody(1, 2, TimeUnit.SECONDS)
        }
        try {
            val service = Retrofit.Builder().baseUrl(server.url("/")).build().create(ApiService::class.java)
            val ctx = RuntimeEnvironment.getApplication()
            val repo = DossierMDRepository(service, TokenStore(ctx), HealthConnectManager(ctx))
            val failure = AtomicReference<Throwable?>(null)
            compose.renderScreen {
                MemberAvatar(
                    repo, FAMILY_ID, "avatar-trickle", "Maya West", hasPhoto = true, photoScanStatus = "clean",
                    onReadFailure = { failure.set(it) },
                )
            }
            val until = System.nanoTime() + TimeUnit.SECONDS.toNanos(40)
            runCatching {
                compose.waitUntil(50_000) {
                    // Delay backing differs between the composition dispatcher and the looper; pump both.
                    ShadowLooper.idleMainLooper(1_000, TimeUnit.MILLISECONDS)
                    failure.get() != null || System.nanoTime() > until
                }
            }
            val error = failure.get()
            Assert.assertTrue("a trickling avatar must give up at the read deadline, got $error", error != null)
            Assert.assertTrue(
                "the deadline must read as a transport failure, got $error",
                OfflinePolicy.isTransportFailure(error),
            )
            compose.onNodeWithText("MW").assertIsDisplayed()
        } finally {
            server.shutdown()
        }
    }

    /**
     * The photo is not a vaulted read, so a failure on it
     * alone — a 502 while a self-hosted server restarts, a read that ran out its deadline on a slow
     * link — never takes the app offline, and no recovery sweep ever follows. Suppressed until a
     * sweep and nothing else, the photo read as "no photo" for the rest of the process.
     */
    @Test fun anAvatarThatFailedWhileTheAppStayedOnlineIsAskedAgainOnceTheRetryWindowPasses() {
        val memberId = "avatar-window"
        val photo = "families/$FAMILY_ID/members/$memberId/photo"
        val api = FakeApi().on(photo, """{"detail":"bad gateway"}""", statusCode = 502)
        val now = java.util.concurrent.atomic.AtomicLong(1_000_000L)
        OfflineState.nowMs = { now.get() }
        try {
            val repo = api.repository()
            val shown = mutableStateOf(true)
            val failures = java.util.concurrent.atomic.AtomicInteger()
            fun photoRequests() = api.requests.count { it == "GET $photo" }
            fun reEnter() {
                compose.runOnIdle { shown.value = false }
                compose.runOnIdle { shown.value = true }
            }
            compose.renderScreen {
                if (shown.value) {
                    MemberAvatar(
                        repo, FAMILY_ID, memberId, "Maya West", hasPhoto = true, photoScanStatus = "clean",
                        onReadFailure = { failures.incrementAndGet() },
                    )
                }
            }
            compose.waitUntil(10_000) { ShadowLooper.idleMainLooper(); failures.get() == 1 }
            val version = OfflineState.recoveryVersion

            // Inside the window: still one request per member, however often its row re-enters.
            now.addAndGet(OfflinePolicy.RECOVERY_RETRY_MAX_MS - 1)
            reEnter()
            runCatching { compose.waitUntil(2_000) { compose.waitForIdle(); photoRequests() > 1 } }
            Assert.assertEquals("re-requested inside the retry window", 1, photoRequests())

            // Past it: asked once more. Still failing, so the window starts again from this failure.
            now.addAndGet(2)
            reEnter()
            compose.waitUntil(20_000) { compose.waitForIdle(); failures.get() == 2 }
            Assert.assertEquals("a failure the app never went offline over must be asked again", 2, photoRequests())
            reEnter()
            runCatching { compose.waitUntil(2_000) { compose.waitForIdle(); photoRequests() > 2 } }
            Assert.assertEquals("the second failure must re-arm the window", 2, photoRequests())

            // The server is back; the next window shows the photo — with no sweep having happened.
            api.onBytes(photo, pngBytes())
            now.addAndGet(OfflinePolicy.RECOVERY_RETRY_MAX_MS)
            reEnter()
            compose.waitUntil(20_000) {
                compose.waitForIdle()
                compose.onAllNodesWithContentDescription("Maya West").fetchSemanticsNodes().isNotEmpty()
            }
            Assert.assertEquals(3, photoRequests())
            compose.onNodeWithContentDescription("Maya West").assertIsDisplayed()
            Assert.assertEquals("no recovery sweep may be what brought it back", version, OfflineState.recoveryVersion)
            Assert.assertFalse(OfflineState.offline)
        } finally {
            api.stop()
        }
    }

    /**
     * Uploading a new photo drops the member's cached avatar (`PersonScreen` → [invalidateMemberAvatar])
     * and remounts it. A failure cached a moment earlier must go with it, or the new photo is not
     * asked for until the next sweep or the retry window.
     */
    @Test fun invalidatingAFailedAvatarAsksForTheNewPhotoAtOnce() {
        val memberId = "avatar-invalidate"
        val photo = "families/$FAMILY_ID/members/$memberId/photo"
        val api = FakeApi().on(photo, """{"detail":"unavailable"}""", statusCode = 503)
        OfflineState.nowMs = { 1_000_000L }
        try {
            val repo = api.repository()
            val shown = mutableStateOf(true)
            val failures = java.util.concurrent.atomic.AtomicInteger()
            fun photoRequests() = api.requests.count { it == "GET $photo" }
            compose.renderScreen {
                if (shown.value) {
                    MemberAvatar(
                        repo, FAMILY_ID, memberId, "Maya West", hasPhoto = true, photoScanStatus = "clean",
                        onReadFailure = { failures.incrementAndGet() },
                    )
                }
            }
            compose.waitUntil(10_000) { ShadowLooper.idleMainLooper(); failures.get() == 1 }
            val version = OfflineState.recoveryVersion

            api.onBytes(photo, pngBytes())
            compose.runOnIdle {
                shown.value = false
                invalidateMemberAvatar(memberId)
            }
            compose.runOnIdle { shown.value = true }
            compose.waitUntil(20_000) {
                compose.waitForIdle()
                compose.onAllNodesWithContentDescription("Maya West").fetchSemanticsNodes().isNotEmpty()
            }
            Assert.assertEquals("the new photo must be asked for straight after invalidation", 2, photoRequests())
            compose.onNodeWithContentDescription("Maya West").assertIsDisplayed()
            Assert.assertEquals(version, OfflineState.recoveryVersion)
        } finally {
            api.stop()
        }
    }

    /**
     * One composition slot, handed another member — the shell's person chip on a route with no
     * member argument does exactly this. `produceState` keeps its value across key changes, so B
     * inherited A's bitmap, the cache-hit check returned early, and A's photo was painted under
     * B's name (the person-switch misattribution class).
     */
    @Test fun aSlotHandedAnotherMemberNeverShowsThePreviousMembersPhoto() {
        val a = "avatar-slot-a"
        val b = "avatar-slot-b"
        val photoB = "families/$FAMILY_ID/members/$b/photo"
        val api = FakeApi()
            .onBytes("families/$FAMILY_ID/members/$a/photo", pngBytes())
            .on(photoB, """{"detail":"unavailable"}""", statusCode = 503)
        try {
            val repo = api.repository()
            val member = mutableStateOf(a to "Alice Adams")
            val failures = java.util.concurrent.atomic.AtomicInteger()
            compose.renderScreen {
                val (id, name) = member.value
                MemberAvatar(repo, FAMILY_ID, id, name, hasPhoto = true, photoScanStatus = "clean", onReadFailure = { failures.incrementAndGet() })
            }
            compose.waitUntil(10_000) {
                ShadowLooper.idleMainLooper()
                compose.onAllNodesWithContentDescription("Alice Adams").fetchSemanticsNodes().isNotEmpty()
            }

            compose.runOnIdle { member.value = b to "Bob Brown" }
            compose.waitUntil(20_000) { compose.waitForIdle(); failures.get() == 1 }
            Assert.assertTrue(
                "A's photo was painted under B's name",
                compose.onAllNodesWithContentDescription("Bob Brown").fetchSemanticsNodes().isEmpty(),
            )
            Assert.assertEquals("B's own photo must be asked for", 1, api.requests.count { it == "GET $photoB" })
            compose.onNodeWithText("BB").assertIsDisplayed()
        } finally {
            api.stop()
        }
    }

    private fun pngBytes(): ByteArray {
        val bitmap = android.graphics.Bitmap.createBitmap(4, 4, android.graphics.Bitmap.Config.ARGB_8888)
        bitmap.eraseColor(android.graphics.Color.RED)
        return java.io.ByteArrayOutputStream()
            .also { bitmap.compress(android.graphics.Bitmap.CompressFormat.PNG, 100, it) }
            .toByteArray()
    }
}
