package com.dossiermd

import androidx.test.core.app.ApplicationProvider
import android.content.Context
import org.json.JSONObject
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import com.dossiermd.licences.loadLibraryNotices
import kotlinx.coroutines.runBlocking
import android.os.Looper
import org.robolectric.Shadows.shadowOf
import org.junit.Assert.assertEquals
import com.dossiermd.licences.libraryNotices
import com.dossiermd.licences.OpenSourceLicencesActivity
import org.robolectric.Robolectric
import android.widget.ListView
import android.widget.LinearLayout
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class GeneratedLicencesTest {
    @Test fun `packaged notices contain the runtime libraries and licence text`() {
        val context = ApplicationProvider.getApplicationContext<Context>()
        val id = context.resources.getIdentifier("aboutlibraries", "raw", context.packageName)
        assertTrue("Build-generated notices must ship in the APK", id != 0)
        val json = JSONObject(context.resources.openRawResource(id).bufferedReader().use { it.readText() })
        val libraries = json.getJSONArray("libraries")
        assertTrue((0 until libraries.length()).any {
            libraries.getJSONObject(it).getString("uniqueId") == "com.squareup.retrofit2:retrofit"
        })
        for (index in 0 until libraries.length()) {
            assertTrue(libraries.getJSONObject(index).getJSONArray("licenses").length() > 0)
        }
        val licenses = json.getJSONObject("licenses")
        assertTrue(licenses.keys().asSequence().any {
            licenses.getJSONObject(it).optString("content").contains("Apache License")
        })
        for (key in licenses.keys()) {
            val licence = licenses.getJSONObject(key)
            if (licence.getString("name") !in listOf("ML Kit Terms of Service", "Android Software Development Kit License")) {
                assertTrue("Missing text for $key", licence.optString("content").isNotBlank())
            }
        }
        val bsd = licenses.getJSONObject("44d1a25c593283261968a15c8cc213cd")
        assertTrue(bsd.getString("content").contains("Copyright 2011 The LibYuv Project Authors"))
        // CameraX 1.7.0's POM names generic BSD-3-Clause for its bundled libyuv; the override in
        // licences/config/libraries keeps libyuv's own notice on camera-core.
        val cameraCore = (0 until libraries.length()).map { libraries.getJSONObject(it) }
            .single { it.getString("uniqueId") == "androidx.camera:camera-core" }.getJSONArray("licenses")
        assertTrue((0 until cameraCore.length()).any { cameraCore.getString(it) == "44d1a25c593283261968a15c8cc213cd" })
        val bcLicence = licenses.getJSONObject("73252b46f36df25ef51a7994de439aea")
        assertTrue(bcLicence.getString("content").contains("The Legion of the Bouncy Castle Inc."))
        assertTrue((0 until libraries.length()).any {
            libraries.getJSONObject(it).getString("uniqueId") == "org.bouncycastle:bcprov-jdk18on"
        })
        assertTrue(licenses.getJSONObject("MIT").getString("content")
            .contains("Copyright 2004-present by the Checker Framework developers"))
        assertTrue(licenses.getJSONObject("BSD-3-Clause").getString("content")
            .contains("Copyright 2008 Google Inc."))
        // The full-text supplements identify these exact libraries, not all future MIT/BSD works.
        val supplemented = (0 until libraries.length()).map { libraries.getJSONObject(it) }
            .filter { library -> (0 until library.getJSONArray("licenses").length()).any {
                library.getJSONArray("licenses").getString(it) in listOf("MIT", "BSD-3-Clause")
            } }.map { "${it.getString("uniqueId")}:${it.getString("artifactVersion")}" }.toSet()
        assertEquals(setOf("org.checkerframework:checker-qual:3.43.0",
            "androidx.camera:camera-core:1.7.0",
            "androidx.datastore:datastore-preferences-external-protobuf:1.3.0",
            "androidx.glance:glance-appwidget-external-protobuf:1.1.1",
            "androidx.health.connect:connect-client-external-protobuf:1.1.0"), supplemented)
        for ((id, source) in listOf(
            "font-hanken-grotesk-ofl" to "Hanken-Grotesk-OFL.txt",
            "font-newsreader-ofl" to "Newsreader-OFL.txt",
        )) {
            assertEquals("The packaged font notice must preserve its pinned complete source",
                java.io.File("../../brand/fonts/$source").readText(Charsets.UTF_8),
                licenses.getJSONObject(id).getString("content"))
        }
        val notices = libraryNotices(json.toString())
        assertEquals(libraries.length(), notices.size)
        assertTrue(notices.first { it.name == "Retrofit" }.text.contains("Apache License"))
        for ((name, copyright) in listOf(
            "Hanken Grotesk" to "Copyright 2021 The Hanken Grotesk Project Authors",
            "Newsreader" to "Copyright 2020 The Newsreader Project Authors",
        )) {
            val notice = notices.single { it.name == name }
            assertTrue(notice.text.contains(copyright))
            assertTrue(notice.text.contains("SIL OPEN FONT LICENSE Version 1.1"))
            assertTrue(notice.text.contains("DISCLAIMER"))
        }
    }

    @Test fun `resource reading and notice parsing run off the main thread`() = runBlocking {
        val notices = loadLibraryNotices {
            assertFalse("Resource I/O must not run on the UI thread",
                Looper.myLooper() == Looper.getMainLooper())
            """{"libraries":[{"uniqueId":"font","name":"Newsreader","licenses":["OFL"]}],
                "licenses":{"OFL":{"name":"SIL OFL 1.1","content":"Font terms"}}}"""
        }
        assertEquals("Newsreader", notices.single().name)
        assertTrue(notices.single().text.contains("Font terms"))
    }

    @Config(shadows = [OffMainJSONObject::class])
    @Test fun `the offline reader displays the generated library list`() {
        OffMainJSONObject.parsed = false
        val activity = Robolectric.buildActivity(OpenSourceLicencesActivity::class.java).setup().get()
        assertEquals("Third-party licences", activity.title)
        val layout = activity.findViewById<android.view.ViewGroup>(android.R.id.content).getChildAt(0) as LinearLayout
        val deadline = System.nanoTime() + java.util.concurrent.TimeUnit.SECONDS.toNanos(5)
        while (layout.childCount < 2 && System.nanoTime() < deadline) {
            shadowOf(Looper.getMainLooper()).idle()
            Thread.sleep(10)
        }
        val list = layout.getChildAt(1) as ListView
        assertTrue((0 until list.count).any { list.getItemAtPosition(it).toString().contains("Retrofit") })
        // The repository NOTICE (licence, Required Notice, clinical and data notices) leads the list.
        assertEquals(com.dossiermd.licences.DOSSIERMD_NOTICE, list.getItemAtPosition(0))
        assertTrue("The actual Activity must parse its inventory off the main thread", OffMainJSONObject.parsed)
    }

    @Test fun `the reader adds system bars to its content padding`() {
        val activity = Robolectric.buildActivity(OpenSourceLicencesActivity::class.java).setup().get()
        val layout = activity.findViewById<android.view.ViewGroup>(android.R.id.content).getChildAt(0)
        val inset = (24 * activity.resources.displayMetrics.density).toInt()
        layout.dispatchApplyWindowInsets(android.view.WindowInsets.Builder()
            .setInsets(android.view.WindowInsets.Type.systemBars(), android.graphics.Insets.of(7, 20, 9, 30))
            .build())
        assertEquals(inset + 7, layout.paddingLeft)
        assertEquals(inset + 20, layout.paddingTop)
        assertEquals(inset + 9, layout.paddingRight)
        assertEquals(inset + 30, layout.paddingBottom)
        // Repeated dispatch must not accumulate padding.
        layout.dispatchApplyWindowInsets(android.view.WindowInsets.Builder()
            .setInsets(android.view.WindowInsets.Type.systemBars(), android.graphics.Insets.of(0, 10, 0, 15))
            .build())
        assertEquals(inset + 10, layout.paddingTop)
        assertEquals(inset + 15, layout.paddingBottom)
    }

    @Test fun `a missing resource shows a plain message`() {
        val activity = Robolectric.buildActivity(OpenSourceLicencesActivity::class.java).setup().get()
        activity.showNotices(0)
        val layout = activity.findViewById<android.view.ViewGroup>(android.R.id.content).getChildAt(0) as LinearLayout
        assertEquals("Licence notices are unavailable.", (layout.getChildAt(1) as android.widget.TextView).text)
    }
}

/** Observes the real Activity's JSONObject construction, including its production dispatch. */
@org.robolectric.annotation.Implements(JSONObject::class)
class OffMainJSONObject {
    @org.robolectric.annotation.RealObject private lateinit var actual: JSONObject
    @org.robolectric.annotation.Implementation
    fun __constructor__(source: String) {
        assertFalse("JSON parsing must not run on the Activity's UI thread", Looper.myLooper() == Looper.getMainLooper())
        org.robolectric.util.reflector.Reflector.reflector(JsonConstructor::class.java, actual).__constructor__(source)
        parsed = true
    }
    @org.robolectric.util.reflector.ForType(JSONObject::class)
    interface JsonConstructor {
        @org.robolectric.util.reflector.Direct fun __constructor__(source: String)
    }
    companion object { @Volatile var parsed = false }
}
