package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
import java.time.LocalDate
import java.time.YearMonth
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import javax.crypto.spec.SecretKeySpec
import okhttp3.mockwebserver.MockResponse
import org.junit.*
import org.junit.Assert.*
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** Months older than the default event read (366 days). Twin: iOS CalendarMonthWindowTests.swift. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class CalendarMonthWindowTest {
    @get:Rule val compose = createComposeRule()
    private val api = FakeApi()
    private val base = "families/$FAMILY_ID"
    private val today = LocalDate.parse("2026-09-09")
    @get:Rule val tmp = TemporaryFolder()
    private val key by lazy { SecretKeySpec(ByteArray(32) { it.toByte() }, "AES") }
    @Volatile private var oldMonthStatus = 200
    private val oldMonthMayAnswer = CountDownLatch(1)
    @Before fun online() = OfflineState.markOnline()
    @After fun stop() {
        oldMonthMayAnswer.countDown()
        OfflineState.markOnline()
        api.stop()
    }

    @Test fun windowIsTheGridOnlyForMonthsTheDefaultReadMisses() {
        listOf(
            "2024-09" to ("2024-08-26" to "2024-10-06"),
            "2025-09" to ("2025-09-01" to "2025-10-12"),
            "2025-10" to null,
            "2026-09" to null,
            "2030-01" to null,
        ).forEach { (month, expected) ->
            val window = calendarGridWindow(YearMonth.parse(month), today)
            assertEquals(month, expected, window?.let { it.start.toString() to it.end.toString() })
        }
    }

    @Test fun aMonthTwoYearsBackShowsItsEventsAndTheirDetails() {
        openMonthTwoYearsBack()
        compose.waitUntilShowing { compose.countOf("Loading this month…") == 0 }
        val reads = api.requestUrls.filter { "/events" in it }
        assertTrue("the agenda's read keeps the default window", "start=" !in reads.first())
        assertTrue(reads.last(), reads.last().endsWith("/events?start=2024-08-26&end=2024-10-06"))
        // A weekly event stored before this week still repeats into it.
        compose.onNodeWithTag("date-2024-09-17").performScrollTo().performClick()
        compose.awaitText("1 event")
        compose.onNodeWithText("Go back").performClick()
        compose.onNodeWithTag("date-2024-09-10").performScrollTo().performClick()
        compose.awaitText("2 events")
        compose.onNode(hasText("Old visit") and hasText("Robert · Appointment")).performClick()
        compose.awaitText("Close")
        compose.onNode(hasText("Old visit") and hasAnyAncestor(isDialog())).assertExists()
    }

    @Test fun aDayOpenedWhileItsMonthLoadsFillsIn() {
        openMonthTwoYearsBack(answer = false)
        compose.onNodeWithTag("date-2024-09-10").performScrollTo().performClick()
        compose.onNode(hasText("Loading this month…") and hasAnyAncestor(isDialog())).assertExists()
        oldMonthMayAnswer.countDown()
        compose.awaitText("2 events")
        compose.onNode(hasText("Old visit") and hasText("Robert · Appointment")).assertExists()
    }

    /** The saved copy holds only the default read, so it cannot say an old month is empty. */
    @Test fun aMonthThatCannotLoadSaysSoAndRetries() {
        oldMonthStatus = 503
        openMonthTwoYearsBack()
        compose.awaitText("Couldn't load this month. Try again.")
        compose.onNodeWithTag("date-2024-09-10").performScrollTo().performClick()
        compose.onNode(hasText("Couldn't load this month. Try again.") and hasAnyAncestor(isDialog())).assertExists()
        compose.onNodeWithText("Go back").performClick()
        oldMonthStatus = 200
        compose.onNodeWithText("Retry month").performScrollTo().performClick()
        compose.waitUntilShowing { compose.countOf("Couldn't load this month. Try again.") + compose.countOf("Loading this month…") == 0 }
        compose.onNodeWithTag("date-2024-09-10").performScrollTo().performClick()
        compose.awaitText("2 events")
    }

    private fun openMonthTwoYearsBack(answer: Boolean = true) {
        if (answer) oldMonthMayAnswer.countDown()
        api.on("$base/members", """[{"id":"mem-1","display_name":"Robert"}]""")
            .on("$base/usage", """{"hide_past_reminders":true}""")
            .onMethodResponse("$base/events", "GET") { request ->
                val old = request.requestUrl?.queryParameter("start") == "2024-08-26"
                if (old) oldMonthMayAnswer.await(30, TimeUnit.SECONDS)
                MockResponse().setHeader("Content-Type", "application/json")
                    .setResponseCode(if (old) oldMonthStatus else 200)
                    .setBody(if (!old) "[]" else """[
                        {"id":"old","member_id":"mem-1","title":"Old visit","event_type":"appointment","status":"completed","scheduled_for":"2024-09-10"},
                        {"id":"weekly","member_id":"mem-1","title":"Physio","event_type":"appointment","status":"scheduled","scheduled_for":"2024-09-03","recurrence_interval":1,"recurrence_unit":"week"}
                    ]""")
            }
        val vault = OfflineVault(tmp.root, { key })
        vault.setActiveScope("user-1", FAMILY_ID)
        vault.write("user-1", FAMILY_ID, VaultDatasets.EVENTS, "[]")
        val repo = api.repository(vault)
        compose.renderScreen { CalendarScreen(repo, testSession(), {}, today = today) }
        compose.awaitText("Nothing scheduled.")
        compose.onNodeWithText("Month view").performClick()
        compose.awaitText("September 2026")
        repeat(24) { compose.onNodeWithContentDescription("Previous month").performScrollTo().performClick() }
        compose.awaitText("September 2024")
    }
}
