package com.dossiermd.ui

import android.app.Activity
import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows
import org.robolectric.annotation.Config

/**
 * Audit → "Export JSON".
 *
 * This feature had never worked in a shipped build. The file was written to the cache ROOT while
 * `res/xml/file_paths.xml` declares only `docs/` and `exports/`, so `FileProvider.getUriForFile`
 * threw `IllegalArgumentException` every time — and the screen's outer handler dressed it up as
 * *"Export couldn't finish. Narrow the date range or try again."* Narrowing never helped: the
 * export could not succeed on any range, at any role.
 *
 * The 1,600-test gate stayed green over it because **all five** existing call sites inject an
 * `onExportJson`, while production passes none — so the real branch had never executed. That is
 * exactly what this drives: the real function, a real `FileProvider`, a real share intent.
 *
 * `FileProvider` caches its `PathStrategy` per authority in a static map, and Robolectric gives
 * each test method its own data directory — so a test inheriting an earlier method's strategy,
 * bound to a cache path that no longer exists, fails with the very `IllegalArgumentException` this
 * test exists to rule out. [FileProviderRootsRule] clears that cache first, whatever ran before.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class AuditExportTest {
    @get:Rule val fileProviderRoots = FileProviderRootsRule()

    @Test
    fun exportWritesUnderADeclaredProviderRootAndSharesTheRealJson() {
        // An ACTIVITY context: `startActivity` from an application context needs
        // FLAG_ACTIVITY_NEW_TASK, and in production this runs from a Compose `LocalContext`,
        // which is the activity. Testing it any other way would test a call the app never makes.
        val activity = Robolectric.buildActivity(Activity::class.java).setup().get()
        val json = """{"family_id":"fam-1","entries":[{"action":"read"}]}"""

        shareAuditJson(activity, json)

        // A FileProvider root the manifest actually declares — the whole defect in one assertion.
        val exports = File(activity.cacheDir, "exports")
        val written = exports.listFiles().orEmpty().filter { it.name.endsWith(".json") }
        assertEquals("one exported file under cacheDir/exports: ${written.map { it.name }}", 1, written.size)
        // An opaque UUID and the producer's fixed suffix, never a descriptive name.
        assertTrue(written.single().name, Regex("[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}\\.json").matches(written.single().name))
        // Not a formality: a share sheet that attaches an empty or truncated file is the same dead
        // end from the user's side, and nothing downstream would report it.
        assertEquals(json, written.single().readText())

        val chooser = Shadows.shadowOf(activity).nextStartedActivity
        requireNotNull(chooser) { "the share sheet was never started" }
        val inner = chooser.getParcelableExtra(android.content.Intent.EXTRA_INTENT, android.content.Intent::class.java)
        requireNotNull(inner) { "chooser carried no send intent" }
        assertEquals(android.content.Intent.ACTION_SEND, inner.action)
        assertEquals("application/json", inner.type)
        val uri = inner.getParcelableExtra(android.content.Intent.EXTRA_STREAM, android.net.Uri::class.java)
        requireNotNull(uri) { "no content:// uri was attached" }
        assertEquals("content", uri.scheme)
        assertEquals("${activity.packageName}.fileprovider", uri.authority)
        // The grant is what makes the receiving app able to read it at all.
        assertTrue(inner.flags and android.content.Intent.FLAG_GRANT_READ_URI_PERMISSION != 0)
    }
}
