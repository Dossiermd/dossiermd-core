package com.dossiermd.ui

import android.app.Application
import android.app.NotificationChannel
import android.app.NotificationManager
import android.provider.Settings
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createAndroidComposeRule
import androidx.lifecycle.Lifecycle
import androidx.test.core.app.ApplicationProvider
import com.dossiermd.notify.CHANNEL_MEDICATION
import com.dossiermd.notify.CHANNEL_REMINDERS
import com.dossiermd.notify.ensureNotificationChannel
import java.time.LocalDate
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config

// TWIN: iOS NotificationsOffBannerTests. The system's own answer is the fake, through its shadow.
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = Application::class)
class NotificationsOffBannerTest {
    @get:Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createAndroidComposeRule<androidx.activity.ComponentActivity>()
    private val context = ApplicationProvider.getApplicationContext<Application>()
    private val manager = context.getSystemService(NotificationManager::class.java)
    private lateinit var api: FakeApi

    @Before fun setup() {
        val base = "families/$FAMILY_ID"
        api = FakeApi().on("$base/members", """[{"id":"mem-1","display_name":"Maya","is_self":true}]""")
            .on("$base/events", """[{"id":"e1","member_id":"mem-1","event_type":"measurement","title":"Weigh in","scheduled_for":"2026-09-08","status":"scheduled"}]""")
            .on("$base/notifications", "[]").on("$base/treatment-cycles", "[]").on("$base/usage", "{}")
            .on("$base/supplements", """[{"id":"m1","member_id":"mem-1","kind":"medication","name":"Metformin","active":true,"frequency":"daily","reminder_times":["08:00"]},
                {"id":"m2","member_id":"mem-1","kind":"medication","name":"No reminder","active":true,"frequency":"daily"}]""")
        ensureNotificationChannel(context)
        shadowOf(manager).setNotificationsEnabled(true)
    }
    @After fun close() { shadowOf(manager).setNotificationsEnabled(true); api.stop() }

    private fun reminders() {
        compose.setContent { RemindersScreen(api.repository(), testSession(), todayDate = LocalDate.of(2026, 9, 7)) }
        compose.awaitText("Metformin")
    }
    private fun comeBack() {
        compose.activityRule.scenario.moveToState(Lifecycle.State.STARTED)
        compose.activityRule.scenario.moveToState(Lifecycle.State.RESUMED)
        compose.waitForIdle()
    }

    @Test fun remindersSayTheyAreBlockedUntilNotificationsAreBackOn() {
        shadowOf(manager).setNotificationsEnabled(false)
        reminders()
        compose.onNodeWithText("Notifications are off for DossierMD, so reminders won't appear.").assertExists()
        compose.onAllNodesWithText("Blocked").assertCountEquals(2)
        compose.onNodeWithText("Off").assertExists()
        compose.onNodeWithText("On").assertDoesNotExist()
        compose.onNodeWithText("Open notification settings").performClick()
        val opened = shadowOf(context).nextStartedActivity
        assertEquals(Settings.ACTION_APP_NOTIFICATION_SETTINGS, opened.action)
        assertEquals(context.packageName, opened.getStringExtra(Settings.EXTRA_APP_PACKAGE))

        shadowOf(manager).setNotificationsEnabled(true)
        comeBack()
        compose.onNodeWithText(NOTIFICATIONS_OFF).assertDoesNotExist()
        compose.onAllNodesWithText("On").assertCountEquals(2)
    }

    @Test fun oneBlockedChannelBlocksOnlyItsReminders() {
        manager.deleteNotificationChannel(CHANNEL_MEDICATION)
        manager.createNotificationChannel(NotificationChannel(CHANNEL_MEDICATION, "Medication reminders", NotificationManager.IMPORTANCE_NONE))
        assertEquals(BlockedReminders(doses = true, others = false), blockedReminders(context))
        reminders()
        compose.onNodeWithText(NOTIFICATIONS_OFF).assertExists()
        compose.onAllNodesWithText("Blocked").assertCountEquals(1)
        compose.onAllNodesWithText("On").assertCountEquals(1)
        manager.deleteNotificationChannel(CHANNEL_REMINDERS)
        assertFalse("a channel not made yet is not blocked", blockedReminders(context).others)
    }

    @Test fun theNotificationsScreenHasTheBannerToo() {
        shadowOf(manager).setNotificationsEnabled(false)
        compose.setContent { NotificationsScreen(api.repository(), testSession(), {}, {}) }
        compose.awaitText(NOTIFICATIONS_OFF)
        compose.onNodeWithText(OPEN_NOTIFICATION_SETTINGS).assertHasClickAction()
    }
}
