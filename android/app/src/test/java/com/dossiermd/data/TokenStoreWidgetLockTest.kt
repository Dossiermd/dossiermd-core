package com.dossiermd.data

import android.content.Context
import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.stringPreferencesKey
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class TokenStoreWidgetLockTest {
    private val tokens = TokenStore(RuntimeEnvironment.getApplication())

    @After fun cleanup() { runBlocking { tokens.clear() } }

    @Test fun aHeadlessStoreReadsTheBackgroundDeadline() = runBlocking {
        tokens.setLockDueAtMs(1_060_000)
        assertEquals(1_060_000L, TokenStore(RuntimeEnvironment.getApplication()).lockDueAtMs())
        tokens.setLockDueAtMs(null)
        assertNull(tokens.lockDueAtMs())
    }

    @Test fun endingTheSessionRemovesTheDeadline() = runBlocking {
        tokens.setLockDueAtMs(1_060_000)
        tokens.clear()
        assertNull(tokens.lockDueAtMs())
    }
    @Test fun dualClockRecordSurvivesProcessRestart() = runBlocking {
        val record = com.dossiermd.widget.appLockDeadline(com.dossiermd.widget.LockClock(1_000_000, 10_000, "boot-1"), 1)
        tokens.setWidgetLockDeadline(record)
        val restored = TokenStore(RuntimeEnvironment.getApplication()).widgetLockDeadline()!!
        assertEquals(record, restored)
        org.junit.Assert.assertTrue(restored.isDue(com.dossiermd.widget.LockClock(1_010_000, 70_000, "boot-1")))
        tokens.setWidgetLockDeadline(null)
        assertNull(tokens.widgetLockDeadline())
    }
    @Suppress("UNCHECKED_CAST")
    private fun prefs(): DataStore<Preferences> {
        val method = Class.forName("com.dossiermd.data.TokenStoreKt").getDeclaredMethod("getDataStore", Context::class.java)
        method.isAccessible = true
        return method.invoke(null, RuntimeEnvironment.getApplication()) as DataStore<Preferences>
    }

    @Test fun malformedLegacyDeadlineMustFailClosed() = runBlocking {
        prefs().edit {
            it.remove(stringPreferencesKey("widget_lock_deadline"))
            it[stringPreferencesKey("lock_due_at_ms")] = "unreadable"
        }
        val record = tokens.widgetLockDeadline()
        org.junit.Assert.assertNotNull(record)
        org.junit.Assert.assertFalse(com.dossiermd.widget.canWriteFromWidget(true, true, lockDeadline = record,
            clock = com.dossiermd.widget.LockClock(1_010_000, 20_000, "boot-1")))
    }

    @Test fun aRecordWithoutTheBackgroundMonotonicReadingMustFailClosed() = runBlocking {
        prefs().edit {
            it[stringPreferencesKey("widget_lock_deadline")] =
                """{"background":1000000,"wall":1060000,"monotonic":70000,"boot":"boot-1"}"""
        }
        val record = tokens.widgetLockDeadline()
        org.junit.Assert.assertNotNull(record)
        org.junit.Assert.assertFalse(com.dossiermd.widget.canWriteFromWidget(true, true, lockDeadline = record,
            clock = com.dossiermd.widget.LockClock(1_010_000, 20_000, "boot-1")))
    }

    // TWIN: Swift WidgetRefreshTests.testUnavailableHeadlessCredentialsKeepWidgetsLocked.
    @Test fun unavailableHeadlessCredentialsKeepWidgetsLocked() = runBlocking {
        tokens.save(TokenPair("fixture-access", "fixture-refresh"))
        val initial = requireNotNull(tokens.credentialsToSeal(requireNotNull(tokens.refreshOwner())))
        tokens.enablePinLock(PinLock.seal("246813", initial.toByteArray()), PinLock.sealFillerDuress(), "246813")
        val headless = TokenStore(RuntimeEnvironment.getApplication(), credentialPreferences = { throw java.io.IOException("fixture") })
        org.junit.Assert.assertTrue(headless.loadFlags() is CredentialLoadState.Unavailable)
        val mode = com.dossiermd.widget.widgetMode(
            lockArmed = headless.biometricEnabled() || headless.pinLockEnabled(),
            hasSession = headless.hasSession(), onKeyguard = false, lockScreenDetail = true)
        assertEquals(com.dossiermd.widget.WidgetMode.LOCKED, mode)
        assertEquals(initial, tokens.credentialsToSeal(requireNotNull(tokens.refreshOwner())))
    }

    @Test fun firstHeadlessRenderHonoursLegacyLocksBeforeMigration() = runBlocking {
        for (pin in listOf(true, false)) {
            tokens.clear()
            prefs().edit {
                it[stringPreferencesKey(if (pin) "pin_enabled" else "biometric_enabled")] = "true"
                it[stringPreferencesKey(if (pin) "enc_refresh_pin" else "enc_refresh")] = "fixture-sealed"
                if (pin) it[stringPreferencesKey("duress_seal")] = "fixture-duress"
            }
            val headless = TokenStore(RuntimeEnvironment.getApplication(), credentialKeyAvailable = { true })
            // Match DossierMDWidget.mode's argument evaluation order, WITHOUT loadFlags first.
            val armed = headless.biometricEnabled() || headless.pinLockEnabled()
            org.junit.Assert.assertTrue(armed)
            org.junit.Assert.assertTrue(if (pin) headless.pinLockArmed() else headless.lockArmed())
            val snapshot = com.dossiermd.widget.WidgetSnapshot(events = listOf(com.dossiermd.widget.WidgetItem("Private fixture", "Person fixture")))
            tokens.setWidgetSnapshot(snapshot.toJson())
            val retained = com.dossiermd.widget.WidgetSnapshot.parse(headless.widgetSnapshot())
            org.junit.Assert.assertFalse(retained.events.isEmpty())
            val mode = com.dossiermd.widget.widgetMode(armed, headless.hasSession(), false, true,
                lockDueAtMs = 1_060_000, nowMs = 1_060_001)
            assertEquals(com.dossiermd.widget.WidgetMode.LOCKED, mode)
        }
    }

    @Test fun unreadableHeadlessStoreCannotRevealAnUnlockedRetainedSnapshot() = runBlocking {
        tokens.save(TokenPair("fixture-access", "fixture-refresh"))
        var unreadable = false
        val headless = TokenStore(RuntimeEnvironment.getApplication(), beforeCredentialRead = {
            if (unreadable) throw java.io.IOException("fixture")
        })
        headless.loadFlags()
        unreadable = true
        val armed = headless.biometricEnabled() || headless.pinLockEnabled()
        assertEquals(com.dossiermd.widget.WidgetMode.LOCKED, com.dossiermd.widget.widgetMode(armed, headless.hasSession(), false, true))
        org.junit.Assert.assertTrue(headless.lockArmed())
        org.junit.Assert.assertTrue(headless.pinLockArmed())
    }

    @Test fun malformedHeadlessCredentialsNeverAllowFullDisclosure() = runBlocking {
        for (raw in listOf("{", """{"version":2,"mode":"none","payload":"fixture"}""",
            StoredCredentials("none", "not-a-record").encode())) {
            tokens.clear()
            prefs().edit { it[stringPreferencesKey("native_credentials_v1")] = raw }
            tokens.setWidgetSnapshot(com.dossiermd.widget.WidgetSnapshot(
                events = listOf(com.dossiermd.widget.WidgetItem("Private fixture", "Person fixture"))).toJson())
            val headless = TokenStore(RuntimeEnvironment.getApplication())
            org.junit.Assert.assertFalse(com.dossiermd.widget.WidgetSnapshot.parse(headless.widgetSnapshot()).events.isEmpty())
            val armed = headless.biometricEnabled() || headless.pinLockEnabled()
            assertEquals(com.dossiermd.widget.WidgetMode.LOCKED,
                com.dossiermd.widget.widgetMode(armed, headless.hasSession(), false, true))
        }
    }

    @Test fun unreadableCanonicalRecordDefaultsToSecureScreenAtActivityStart() = runBlocking {
        for (raw in listOf("{", """{"version":2,"mode":"none","payload":"fixture"}""")) {
            tokens.clear()
            prefs().edit { it[stringPreferencesKey("native_credentials_v1")] = raw }
            org.junit.Assert.assertTrue(TokenStore(RuntimeEnvironment.getApplication()).secureScreenEnabled())
        }
        tokens.setSecureScreen(false)
        org.junit.Assert.assertFalse(tokens.secureScreenEnabled())
    }

}
