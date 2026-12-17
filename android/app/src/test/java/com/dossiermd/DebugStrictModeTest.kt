package com.dossiermd

import android.content.Context
import android.content.ContextWrapper
import android.os.StrictMode
import com.dossiermd.data.ApiEnvironment
import com.dossiermd.data.PinLock
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assume
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.util.ReflectionHelpers
import org.robolectric.util.ReflectionHelpers.ClassParameter

/**
 * Debug builds report main-thread disk and network I/O.
 *
 * "Never on the UI thread" was written into at least six kdocs and enforced nowhere, so the
 * encrypted-vault and DataStore reads that crept onto Main were only ever found by an ANR on a slow
 * device. [enableDebugStrictMode] makes a debug build say so in logcat the first time it happens.
 *
 * Log only, and nothing the platform already does is taken away: `ThreadPolicy.Builder()` starts
 * from an EMPTY mask, so building a fresh policy would silently drop the platform default that
 * throws `NetworkOnMainThreadException` (and `VmPolicy.Builder()` the one that throws on a
 * `file://` URI exposure) — a debug build would then stop crashing on a bug a release build crashes
 * on. The masks are hidden API, so they are read by reflection.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class DebugStrictModeTest {
    private val savedThread = StrictMode.getThreadPolicy()
    private val savedVm = StrictMode.getVmPolicy()

    @After fun restore() {
        StrictMode.setThreadPolicy(savedThread)
        StrictMode.setVmPolicy(savedVm)
    }

    @Test fun mainThreadIoIsLoggedAndNeverKillsTheProcess() {
        // The platform's own app default: network on the main thread throws.
        StrictMode.setThreadPolicy(StrictMode.ThreadPolicy.Builder().detectNetwork().penaltyDeathOnNetwork().build())

        enableDebugStrictMode()

        val mask = maskOf(StrictMode.getThreadPolicy())
        for (flag in listOf("DETECT_THREAD_DISK_READ", "DETECT_THREAD_DISK_WRITE", "DETECT_THREAD_NETWORK", "PENALTY_LOG")) {
            assertEquals("$flag is not set", true, mask has flag)
        }
        for (flag in listOf("PENALTY_DEATH", "PENALTY_DIALOG")) {
            assertEquals("$flag would crash or interrupt a debug build on an existing violation", false, mask has flag)
        }
        assertEquals("the platform's NetworkOnMainThreadException default was dropped", true, mask has "PENALTY_DEATH_ON_NETWORK")
    }

    @Test fun leaksAreLoggedAndThePlatformVmDefaultsSurvive() {
        StrictMode.setVmPolicy(StrictMode.VmPolicy.Builder().detectFileUriExposure().build())

        enableDebugStrictMode()

        val mask = maskOf(StrictMode.getVmPolicy())
        for (flag in listOf("DETECT_VM_CLOSABLE_LEAKS", "DETECT_VM_CURSOR_LEAKS", "DETECT_VM_ACTIVITY_LEAKS",
            "DETECT_VM_REGISTRATION_LEAKS", "PENALTY_LOG")) {
            assertEquals("$flag is not set", true, mask has flag)
        }
        assertEquals("PENALTY_DEATH would crash a debug build on an existing leak", false, mask has "PENALTY_DEATH")
        assertEquals("the platform's file-URI exposure check was dropped", true, mask has "DETECT_VM_FILE_URI_EXPOSURE")
    }

    @Test fun aDebugBuildArmsItFirstThingAtStartup() {
        Assume.assumeTrue("StrictMode is armed in debug builds only", BuildConfig.DEBUG)
        StrictMode.setThreadPolicy(StrictMode.ThreadPolicy.LAX)
        val previousEnvironment = ApiEnvironment.current
        // onCreate also installs the Keystore PIN wrap, a process-wide object. The JVM has no
        // AndroidKeyStore, so leaving it behind breaks every later PIN test in this sandbox.
        val previousPinWrap = PinLock.outer
        // The real Application, given the Robolectric one as its base context (the harness's
        // `realApp` pattern) — so this is `DossierMDApp.onCreate` itself, not the helper it calls.
        val app = DossierMDApp()
        ReflectionHelpers.callInstanceMethod<Void>(
            ContextWrapper::class.java, app, "attachBaseContext",
            ClassParameter.from(Context::class.java, RuntimeEnvironment.getApplication()),
        )
        // The rest of onCreate schedules WorkManager, which Robolectric never initialises, so it
        // throws further down. The line under test runs before anything that can.
        try { runCatching { app.onCreate() } } finally {
            ApiEnvironment.set(previousEnvironment)
            PinLock.outer = previousPinWrap
        }

        assertEquals(
            "DossierMDApp.onCreate no longer arms StrictMode before the rest of startup",
            true, maskOf(StrictMode.getThreadPolicy()) has "DETECT_THREAD_DISK_READ",
        )
    }

    private fun maskOf(policy: Any): Int =
        policy.javaClass.getDeclaredField("mask").apply { isAccessible = true }.getInt(policy)

    private infix fun Int.has(flag: String): Boolean {
        val bit = StrictMode::class.java.getDeclaredField(flag).apply { isAccessible = true }.getInt(null)
        return (this and bit) == bit
    }
}
