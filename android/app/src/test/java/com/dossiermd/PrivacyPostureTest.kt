package com.dossiermd

import android.app.Activity
import android.view.WindowManager
import com.dossiermd.data.TokenStore
import com.dossiermd.data.NativeRefreshFixtures
import com.dossiermd.ui.setSecure
import java.io.File
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Before
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config

/**
 * The app's two device-privacy postures: screenshots/recents, and cleartext traffic.
 *
 * Each assertion below is labelled REGRESSION (it fails at the commit before this one) or PREMISE
 * (it passed already and is pinned so a later change cannot quietly remove the ground the fix
 * stands on). That distinction matters: a test file presented as "+8 regression tests" when three
 * of them could never fail is how a gate ends up attesting nothing.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class PrivacyPostureTest {
    private val tokens = TokenStore(RuntimeEnvironment.getApplication())

    @Before fun setup() { runBlocking { tokens.save(NativeRefreshFixtures.legacyPair()) } }

    @After
    fun cleanup() {
        runBlocking { tokens.clear() }
    }

    // --- FLAG_SECURE: the predicate ----------------------------------------------------------

    /** REGRESSION. A locked medical app used to leave a readable recents thumbnail. */
    @Test
    fun blockScreenshotsDefaultsOnWhenTheBiometricLockIsArmed() = runBlocking {
        tokens.enableBiometric("salt:iv:ct")
        assertTrue(tokens.secureScreenEnabled())
    }

    /** REGRESSION. Same rule for the PIN lock — it is the one available with no biometrics. */
    @Test
    fun blockScreenshotsDefaultsOnWhenThePinLockIsArmed() = runBlocking {
        tokens.enablePinLock("sealed-real", "sealed-duress")
        assertTrue(tokens.secureScreenEnabled())
    }

    /**
     * REGRESSION, and the reason this is a DEFAULT rather than an override.
     *
     * A patient screenshotting a result to send a clinician is a real use, so an explicit OFF has
     * to survive arming a lock — otherwise the Settings switch reads OFF while screenshots are
     * silently blocked, which is a lying UI.
     */
    @Test
    fun anExplicitChoiceAlwaysBeatsTheLockDefault() = runBlocking {
        tokens.enableBiometric("salt:iv:ct")
        tokens.setSecureScreen(false)
        assertFalse("an explicit OFF must survive an armed lock", tokens.secureScreenEnabled())

        runBlocking { tokens.clear() }
        tokens.setSecureScreen(true)
        assertTrue("an explicit ON must survive with no lock at all", tokens.secureScreenEnabled())
    }

    /** PREMISE. Pins that we did NOT go permanently-secure by the back door. */
    @Test
    fun withNoLockAndNoChoiceScreenshotsStayAllowed() = runBlocking {
        assertFalse(tokens.secureScreenEnabled())
    }

    /**
     * REGRESSION only in the sense that the symbol does not exist before this commit: what it
     * proves is the half a boolean predicate cannot — that the shared helper really moves the
     * platform flag, in both directions. The flag used to be written out inline in two places.
     */
    @Test
    fun setSecureTogglesTheWindowFlag() {
        val activity = Robolectric.buildActivity(Activity::class.java).setup().get()
        val flag = WindowManager.LayoutParams.FLAG_SECURE

        activity.window.setSecure(true)
        assertTrue((activity.window.attributes.flags and flag) != 0)

        activity.window.setSecure(false)
        assertEquals(0, activity.window.attributes.flags and flag)
    }

    // --- Cleartext traffic --------------------------------------------------------------------

    /**
     * REGRESSION. A SOURCE read, deliberately.
     *
     * The claim is about the RELEASE variant, and a debug unit test cannot reach release
     * resources: `RuntimeEnvironment`'s merged manifest here is the debug one, which legitimately
     * permits cleartext. So this asserts the shipped policy as written, and the build itself is
     * what proves the packaged result (the gate on this change dumps
     * `res/xml/network_security_config.xml` out of `app-release-unsigned.apk` with aapt2 and reads
     * `cleartextTrafficPermitted=false`).
     */
    @Test
    fun cleartextIsDeniedInMainAndPermittedOnlyByTheDebugOverlay() {
        val manifest = moduleFile("src/main/AndroidManifest.xml").readText()
        assertTrue(
            "the manifest must name the network-security-config",
            manifest.contains("android:networkSecurityConfig=\"@xml/network_security_config\""),
        )
        assertFalse(
            "usesCleartextTraffic must be gone entirely, not set false — with minSdk 26 the " +
                "config always wins, so keeping the attribute is a second, weaker statement",
            manifest.contains("usesCleartextTraffic"),
        )

        val shipped = moduleFile("src/main/res/xml/network_security_config.xml").readText()
        assertTrue(shipped.contains("cleartextTrafficPermitted=\"false\""))
        assertFalse(
            "the shipped config must not permit cleartext anywhere",
            shipped.contains("cleartextTrafficPermitted=\"true\""),
        )

        val debugOverride = moduleFile("src/debug/res/xml/network_security_config.xml")
        assertTrue(
            "the debug overlay is what keeps the http dev loop and the MockWebServer tests working",
            debugOverride.isFile,
        )
        assertTrue(debugOverride.readText().contains("cleartextTrafficPermitted=\"true\""))
    }

    /**
     * Walk up to the `:app` module directory. Copied from `ui/QuickAddTargetRedesignTest`'s
     * `uiSources()` rather than reinvented: bounded, and loud if the layout ever changes.
     */
    private fun moduleFile(relative: String): File {
        var dir = File(".").absoluteFile
        repeat(8) {
            val candidate = File(dir, "src/main/AndroidManifest.xml")
            if (candidate.isFile) return File(dir, relative)
            dir = dir.parentFile ?: return@repeat
        }
        error("could not find the :app module dir from ${File(".").absolutePath}")
    }
}
