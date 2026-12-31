package com.dossiermd

import android.content.Context
import android.content.Intent
import com.dossiermd.data.NotificationOut
import com.dossiermd.notify.reminderTapIntent
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config

// A bare Application on purpose. This module includes Android resources in its unit tests
// (`isIncludeAndroidResources`), so Robolectric reads the merged manifest and would otherwise
// instantiate the real `DossierMDApp` — whose `onCreate` schedules WorkManager, which Robolectric
// never initialises (androidx.startup's provider does not run). Nothing here needs the app's DI.
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class ReminderIntentTest {

    private val context: Context get() = RuntimeEnvironment.getApplication()

    @Test
    fun `OS reminder intents carry the same member-aware routes as the in-app bell`() {
        val cases = listOf(
            notification("sleep", "member-sleep") to "sleep/member-sleep?log=true",
            notification("journal", "member-journal") to "journal/member-journal",
            notification("cycle", "member-cycle") to "cycle/member-cycle",
            notification("assessment", "member-assessment", "phq9") to
                "assessments/member-assessment?take=phq9",
            notification(
                eventType = "checkin",
                memberId = "member-checkin",
                recordId = "condition-42",
            ) to "condition/condition-42?do=checkin",
        )

        cases.forEach { (notification, expectedRoute) ->
            val intent = reminderTapIntent(context, notification)
            assertEquals(expectedRoute, intent.getStringExtra(MainActivity.EXTRA_NAV_ROUTE))
            assertEquals(expectedRoute, navRouteFromIntent(intent))
        }
    }

    @Test
    fun `a dose reminder names its person and nothing else`() {
        val intent = reminderTapIntent(context, notification("supplement", "member-dose").copy(supplement_id = "item-1"))
        assertEquals("member-dose", doseMemberFromIntent(intent))
        assertNull(navRouteFromIntent(intent))
        assertNull(doseMemberFromIntent(Intent().putExtra(MainActivity.EXTRA_DOSE_MEMBER, "x/../security")))
    }

    @Test
    fun `intent consumption drops a route outside the strict allowlist`() {
        val intent = Intent().putExtra(
            MainActivity.EXTRA_NAV_ROUTE,
            "sleep/../../security?log=true",
        )

        assertNull(navRouteFromIntent(intent))
    }

    private fun notification(
        eventType: String,
        memberId: String,
        questionnaireKey: String? = null,
        recordId: String? = null,
    ) = NotificationOut(
        id = "notification-$eventType",
        member_id = memberId,
        event_type = eventType,
        questionnaire_key = questionnaireKey,
        record_id = recordId,
    )
}
