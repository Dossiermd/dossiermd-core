package com.dossiermd

import com.dossiermd.data.TokenPair
import com.dossiermd.data.TokenStore
import com.dossiermd.notify.GpsRecorderService
import com.dossiermd.notify.RouteRecorder
import com.dossiermd.ui.LocalPhi
import com.dossiermd.ui.PendingTrackStore
import com.dossiermd.ui.VoiceCaptureLog
import android.location.LocationManager
import android.os.Looper
import java.time.LocalDate
import java.io.File
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config

/**
 * The device-local PHI registry ([LocalPhi]) — the Android half of the web `LOCAL_PHI_KEYS` fix:
 * signing out used to leave the in-progress workout draft (exercise names, loads, reps, family +
 * member ids) and a recorded GPS track in plaintext on the device for the next person to pick up
 * the phone.
 *
 * `TokenStore.clear()` clears everything named here — but it is NOT "the one funnel every session
 * end goes through". The duress branch deliberately must not call it (that would destroy the sealed
 * real refresh and the decoy would stop being recoverable), so for a decoyed phone the registry was
 * skipped BY CONSTRUCTION until that branch was made to call [LocalPhi.clearAll] itself.
 * Three callers now — `clear()`, `rejectRefresh()` and the duress
 * branch; keep it that way when adding a fourth session end.
 *
 * **This file used to say those calls "can only be exercised on a device". That was wrong, and it
 * is why the registry went years without an end-to-end test while four cache writers accumulated
 * decrypted bytes outside it.** Robolectric gives a real `Context` and a real DataStore, so the
 * tests below drive the ACTUAL funnel (`TokenStore.clear()`), not `LocalPhi.clearAll` directly — a
 * registry that works while the funnel is unwired is exactly the bug class here.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class LocalPhiTest {
    private val app = RuntimeEnvironment.getApplication()
    private val tokens = TokenStore(app)

    @After
    fun cleanup() {
        runBlocking { tokens.clear() }
        RouteRecorder.discard()
        VoiceCaptureLog.clear()
    }

    // --- the registry itself (no Context needed) ----------------------------------------------

    @Test
    fun registry_holds_every_store_that_persists_decrypted_content() {
        assertTrue(
            "the live-workout draft must be cleared with the session",
            "workout_draft" in LocalPhi.KEY_NAMES,
        )
        assertTrue(
            "a finished-but-unsaved GPS track is a location history — clear it too",
            "pending_track" in LocalPhi.KEY_NAMES,
        )
    }

    @Test
    fun registry_leaves_preferences_alone() {
        // Starred exercise names are a picker preference, not user content — the web twin
        // `dm.exercise.favs` is out of its registry for the same reason. Wiping preferences
        // on sign-out is a different (and unwanted) behaviour.
        assertTrue(
            "exercise favourites are a preference, not PHI",
            "exercise_favs" !in LocalPhi.KEY_NAMES,
        )
    }

    /**
     * Anything the FileProvider can hand to another app must be swept.
     *
     * `res/xml/file_paths.xml` is the declaration of what leaves this app, so it is the honest
     * cross-check on the directory list — in BOTH directions, because a path added there later is
     * exactly how decrypted bytes would start accumulating outside the registry again.
     */
    @Test
    fun every_fileprovider_cache_path_is_registered() {
        val xml = moduleFile("src/main/res/xml/file_paths.xml").readText()
        val declared = Regex("""path="([^"]+)"""").findAll(xml).map { it.groupValues[1].trim('/') }.toSet()
        for (path in declared) {
            assertTrue(
                "$path is exposed to the FileProvider but is not in LocalPhi.CACHE_DIR_NAMES, " +
                    "so decrypted bytes there would survive sign-out and the duress wipe",
                path in LocalPhi.CACHE_DIR_NAMES,
            )
        }
        assertTrue("file_paths.xml declared no cache paths — has it moved?", declared.isNotEmpty())
    }

    // --- the real funnel ----------------------------------------------------------------------

    /**
     * REGRESSION. The whole point of the slice: decrypted documents, camera captures, meal photos
     * and — worst — the portable ARCHIVE of the entire family record accumulated in `cacheDir` and
     * nothing ever deleted them. They survived sign-out, session rejection and the duress decoy, so
     * the decoy opened as a convincing empty app with a file manager one `content://` away from the
     * victim's records.
     */
    @Test
    fun signing_out_sweeps_every_registered_cache_directory() {
        val planted = LocalPhi.CACHE_DIR_NAMES.map { name ->
            File(LocalPhi.cacheDir(app, name), "decrypted.bin").apply { writeText("PHI") }
        }
        // A nested directory too: `deleteRecursively` is what makes a subdirectory safe to leave.
        val nested = File(LocalPhi.cacheDir(app, "docs"), "sub/deep.bin").apply {
            parentFile?.mkdirs()
            writeText("PHI")
        }
        planted.forEach { assertTrue("fixture not written: $it", it.isFile) }

        runBlocking {
            tokens.save(TokenPair("access", "refresh"))
            tokens.clear()
        }

        planted.forEach { assertFalse("${it.parentFile?.name}/ was not swept", it.exists()) }
        assertFalse("a nested decrypted file survived", nested.exists())
        // The directories themselves stay: createTempFile throws if its directory has vanished, and
        // a FileProvider path bound to a missing cache dir has already cost this app a dead feature.
        LocalPhi.CACHE_DIR_NAMES.forEach {
            assertTrue("$it/ must still exist", File(app.cacheDir, it).isDirectory)
        }
    }

    /** A file just handed to another app stays, because that app may still be reading it. */
    @Test
    fun only_files_older_than_an_hour_are_cleared_from_every_cache_directory() {
        val now = System.currentTimeMillis()
        fun plant(dir: String, name: String, modified: Long) =
            File(LocalPhi.cacheDir(app, dir), name).apply { writeText("PHI"); assertTrue(setLastModified(modified)) }
        val minute = 60_000L
        for (dir in LocalPhi.CACHE_DIR_NAMES) {
            val old = plant(dir, "old.bin", now - 61 * minute)
            val recent = plant(dir, "recent.bin", now - 58 * minute)
            val future = plant(dir, "future.bin", now + 120 * minute)

            LocalPhi.clearOldFiles(app)

            assertFalse("$dir/ kept an old file", old.exists())
            assertFalse("$dir/ kept a file dated in the future", future.exists())
            assertTrue("$dir/ lost a file another app may be reading", recent.exists())
            recent.delete()
        }
    }

    /** The background job runs while a screen may wait behind another app: what only that screen reads stays. */
    @Test
    fun the_background_job_keeps_the_running_apps_own_files_but_not_shared_ones() {
        val hoursAgo = System.currentTimeMillis() - 2 * LocalPhi.OPENED_FILE_MS
        fun plant(dir: String, name: String) =
            File(LocalPhi.cacheDir(app, dir), name).apply { writeText("PHI"); assertTrue(setLastModified(hoursAgo)) }
        val id = java.util.UUID.randomUUID()
        val shared = plant("docs", "$id.pdf")
        val own = listOf(plant("docs", "scan_1.jpg"), plant("previews", "preview-1.tmp"),
            plant("exports", "${LocalPhi.IMPORT_PREFIX}$id.partial"))

        LocalPhi.clearOldFiles(app, keepOwnSince = hoursAgo - 1000)
        assertFalse(shared.exists())
        own.forEach { assertTrue("${it.name} may still be needed", it.exists()) }

        // Written before this process started, so no screen has them.
        LocalPhi.clearOldFiles(app, keepOwnSince = hoursAgo + 1000)
        own.forEach { assertFalse("${it.name} was left behind", it.exists()) }
    }

    /** A killed app can leave an opened archive, a photo or a scan behind. */
    @Test
    fun a_file_left_behind_is_cleared_whatever_its_age() {
        val exports = LocalPhi.cacheDir(app, "exports")
        val left = File(exports, "${LocalPhi.IMPORT_PREFIX}1.partial").apply { writeText("PHI") }
        val photo = File(LocalPhi.cacheDir(app, "docs"), "photo_1.jpg").apply { writeText("PHI") }
        val scan = File(LocalPhi.cacheDir(app, "mlkit_docscan_ui_client"), "1.pdf").apply { writeText("PHI") }
        val shared = File(exports, "archive.zip").apply { writeText("PHI") }

        // Written by this process, so an open form may still need them.
        LocalPhi.clearLeftBehind(app, before = System.currentTimeMillis() - 60_000)
        listOf(left, photo, scan).forEach { assertTrue("${it.name} may still be needed", it.exists()) }

        LocalPhi.clearLeftBehind(app, before = System.currentTimeMillis() + 60_000)

        listOf(left, photo, scan).forEach { assertFalse("${it.name} was left behind", it.exists()) }
        assertTrue("a file another app may be reading", shared.delete())
    }

    /**
     * REGRESSION, and a cross-account leak that appears in no audit document.
     *
     * `GpsRecorderService.stop()` only unbinds the location listener; [RouteRecorder] is a
     * PROCESS-global point list. Sign out mid-run on a shared phone and the buffer survived into
     * the next person's session, where the Exercise screen draws its recorder card and the Finish
     * button posts those points against whoever is selected NOW — offering one person's route, home
     * to home, to be saved under another person's name.
     */
    @Test
    fun signing_out_discards_the_in_memory_route_buffer() {
        RouteRecorder.points.add(com.dossiermd.data.RoutePoint(lat = 51.5074, lng = -0.1278))
        assertEquals(1, RouteRecorder.points.size)

        runBlocking {
            tokens.save(TokenPair("access", "refresh"))
            tokens.clear()
        }

        assertTrue("the previous session's GPS track survived sign-out", RouteRecorder.points.isEmpty())
    }

    private fun fix(lat: Double) = android.location.Location("gps").apply {
        latitude = lat; longitude = -0.1278
        time = System.currentTimeMillis(); elapsedRealtimeNanos = android.os.SystemClock.elapsedRealtimeNanos()
    }

    /** The real recorder service writes the route to disk as fixes arrive, unreadable without the
     *  key, and signing out deletes it. */
    @Test
    fun a_recording_is_kept_sealed_as_it_grows_and_signing_out_deletes_it() {
        PendingTrackStore.key = { javax.crypto.spec.SecretKeySpec(ByteArray(32) { 7 }, "AES") }
        shadowOf(app).grantPermissions(android.Manifest.permission.ACCESS_FINE_LOCATION)
        runBlocking { tokens.save(TokenPair("access", "refresh")) }
        RouteRecorder.begin("mem-1")
        val service = Robolectric.buildService(GpsRecorderService::class.java).create().startCommand(0, 1)
        val gps = shadowOf(app.getSystemService(LocationManager::class.java))
        fun stored() = runBlocking { PendingTrackStore.load(app) }

        gps.simulateLocation(fix(51.5074))
        shadowOf(Looper.getMainLooper()).idle()
        assertEquals("nothing is due yet", null, stored())
        shadowOf(Looper.getMainLooper()).idleFor(java.time.Duration.ofSeconds(31))
        gps.simulateLocation(fix(51.5174))
        val deadline = System.nanoTime() + 10_000_000_000
        while (stored() == null && System.nanoTime() < deadline) {
            shadowOf(Looper.getMainLooper()).idle()
            Thread.sleep(10)
        }
        assertEquals(listOf(51.5074, 51.5174), stored()?.points?.map { it.lat })
        // The store stays where the first test in this JVM that signed in or out opened it.
        val onDisk = app.dataDir.parentFile!!.parentFile!!.listFiles().orEmpty()
            .map { File(it, "${app.dataDir.name}/files/datastore/mm_workout.preferences_pb") }
            .filter { it.exists() }.map { String(it.readBytes(), Charsets.ISO_8859_1) }
        assertTrue(onDisk.any { "pending_track" in it })
        assertFalse("the route is readable on disk", onDisk.any { "51.5" in it })

        runBlocking { tokens.clear() }
        assertEquals("the kept route survived sign-out", null, stored())
        service.destroy()
    }

    /**
     * REGRESSION. `VoiceCaptureLog` (`VoiceAssistant.kt`) is a fifth in-memory PHI cache, added
     * after this file's original fix — it holds decrypted, human-readable titles describing
     * health data ("Blood pressure — Robert") for the life of the process. Added late enough that
     * it was not wired into the funnel: this pins it the same way the GPS buffer above is pinned,
     * so a sixth cache added later without a matching test here is the anomaly, not the norm.
     */
    @Test
    fun signing_out_clears_the_voice_capture_log() {
        val today = LocalDate.now()
        VoiceCaptureLog.record("fam-1", "mem-1", "Blood pressure — Robert", "${today}T08:00:00Z")
        assertTrue(VoiceCaptureLog.today("fam-1", "mem-1", today).isNotEmpty())

        runBlocking {
            tokens.save(TokenPair("access", "refresh"))
            tokens.clear()
        }

        assertTrue(
            "a voice capture's title survived sign-out",
            VoiceCaptureLog.today("fam-1", "mem-1", today).isEmpty(),
        )
    }

    /** Walk up to the `:app` module dir — bounded and loud, the house pattern for a source read. */
    private fun moduleFile(relative: String): File {
        var dir = File(".").absoluteFile
        repeat(8) {
            if (File(dir, "src/main/AndroidManifest.xml").isFile) return File(dir, relative)
            dir = dir.parentFile ?: return@repeat
        }
        error("could not find the :app module dir from ${File(".").absolutePath}")
    }
}
