package com.dossiermd.ui

import androidx.test.core.app.ApplicationProvider
import com.dossiermd.data.TokenStore
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test
import org.robolectric.RobolectricTestRunner
import org.junit.runner.RunWith
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class TodayPrefsStoreTest {
    @Test fun prefsRoundTripAndAreWipedOnSignOut() {
        val app = ApplicationProvider.getApplicationContext<android.content.Context>()
        val tokens = TokenStore(app)
        runBlocking {
            tokens.setTodayPrefsRaw("user-1", TodayPrefs(hidden = setOf("coming_up")).encode())
            tokens.setQuickLogUsageRaw("user-1", "food@1")
            assertEquals(setOf("coming_up"), TodayPrefs.decode(tokens.todayPrefsRaw("user-1")).hidden)
            tokens.clear()
            assertNull(tokens.todayPrefsRaw("user-1"))
            assertNull(tokens.quickLogUsageRaw("user-1"))
        }
    }
}
