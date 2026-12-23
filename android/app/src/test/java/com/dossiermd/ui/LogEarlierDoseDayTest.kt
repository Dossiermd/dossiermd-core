package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.lifecycle.viewModelScope
import com.google.gson.JsonParser
import kotlinx.coroutines.cancel
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import java.time.LocalDate
import java.time.OffsetDateTime
import java.time.ZoneId

/** "Earlier…" files a dose on its schedule's own day. TWIN: web SupplementsPage.test.tsx, iOS
 *  QuickDoseRowsTests.swift. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class LogEarlierDoseDayTest {
    @get:Rule val compose = createComposeRule()
    private val api = FakeApi()
    private val base = "families/$FAMILY_ID"
    private var model: MainViewModel? = null

    @After fun cleanup() {
        compose.runOnIdle { model?.viewModelScope?.cancel() }
        ActivePerson.memberId = null
        DateFormatPrefs.clear()
        api.stop()
    }

    /** The item's detail sheet, for a schedule one day ahead of the account. */
    private fun openItem() {
        ActivePerson.memberId = null
        api.on("$base/members", """[{"id":"mem-1","display_name":"Maya","is_self":true}]""")
        api.on("$base/supplements", """[{"id":"s1","member_id":"mem-1","kind":"medication","active":true,"name":"Sertraline","dose":50,"dose_unit":"mg","frequency":"daily","target_per_day":1,"started_on":"2026-01-01","schedule":{"pattern":"daily","every":1,"weekdays":[],"anchor_date":"2026-01-01","slots":[{"time":"08:00"}],"remind":false,"tz":"Pacific/Kiritimati"}}]""")
        api.on("$base/supplement-intakes", "[]")
        api.onMethod("$base/supplements/s1/log", "POST", """{"id":"i1","supplement_id":"s1","member_id":"mem-1","taken_on":"2026-01-02","source":"manual"}""")
        // Honolulu is always exactly one calendar day behind Kiritimati, whatever the time now.
        val session = testSession(format = AccountFormatPreferences(country = "GB", timezone = "Pacific/Honolulu", date_style = "ymd", time_style = "h24"))
        val vm = compose.loggedInTestViewModel(api.repository(), session).also { model = it }
        compose.renderScreen { SupplementsScreen(vm, session, "medication", "mem-1", LocalDate.now(ZoneId.of("Pacific/Honolulu"))) }
        compose.awaitText("Sertraline 50 mg")
        compose.onNode(hasContentDescription("Sertraline 50 mg", substring = true) and hasClickAction()).performScrollTo().performClick()
        compose.awaitText("Earlier…")
    }

    @Test fun theDoseHistoryRunsToTheSchedulesOwnDay() {
        openItem()
        val end = LocalDate.now(ZoneId.of("Pacific/Kiritimati")).toString()
        compose.onNodeWithText("Every logged dose, by day").performScrollTo().performClick()
        compose.waitUntil(10_000) {
            api.requestUrls.any { "supplement-intakes" in it && "supplement_id=s1" in it && "end=$end" in it }
        }
    }

    @Test fun anEarlierDoseIsFiledOnItsSchedulesOwnDay() {
        openItem()
        compose.onNodeWithText("Earlier…").performClick()
        compose.awaitText("Log earlier dose")
        compose.onNode(hasText("Log", substring = false) and hasAnyAncestor(isDialog())).performClick()
        fun writes() = api.requestBodies.filter { it.first == "POST" && it.second == "$base/supplements/s1/log" }
        compose.waitUntil(10_000) { writes().isNotEmpty() }
        val body = JsonParser.parseString(writes().single().third).asJsonObject
        val typed = OffsetDateTime.parse(body["taken_at"].asString).atZoneSameInstant(ZoneId.of("Pacific/Honolulu")).toLocalDate()
        Assert.assertEquals(typed.plusDays(1).toString(), body["taken_on"].asString)
    }
}
