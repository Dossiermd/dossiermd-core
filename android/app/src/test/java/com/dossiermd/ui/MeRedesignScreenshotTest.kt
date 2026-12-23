package com.dossiermd.ui

import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.hasContentDescription
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isSelectable
import androidx.compose.ui.test.isSelected
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import com.dossiermd.ui.theme.ThemeMode
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.LocalDate

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class MeRedesignScreenshotTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val today = LocalDate.of(2026,9,7)
    @Before fun setup() {
        api = FakeApi()
        api.on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Maya Ellison","is_self":true,"user_id":"user-1","birth_date":"1987-01-01","sex":"female"}]""")
        api.onQuery("families/$FAMILY_ID/supplements", mapOf("kind" to "medication"), """[{"id":"med","member_id":"mem-1","kind":"medication","name":"Sumatriptan","active":true,"dose":50,"dose_unit":"mg","frequency":"as_needed"}]""")
        api.onQuery("families/$FAMILY_ID/supplements", mapOf("kind" to "supplement"), """[{"id":"sup","member_id":"mem-1","kind":"supplement","name":"Vitamin D3","active":true,"dose":1000,"dose_unit":"IU","frequency":"daily","target_per_day":1,"doses_today":1,"taken_today":true}]""")
        api.on("families/$FAMILY_ID/records", """[{"id":"allergy","member_id":"mem-1","record_type":"allergy","title":"Penicillin","occurred_on":"2010-01-01"}]""")
        api.on("families/$FAMILY_ID/events", """[{"id":"appointment","member_id":"mem-1","event_type":"appointment","title":"Annual review","scheduled_for":"2026-09-26","status":"scheduled"}]""")
        listOf("weight", "resting_heart_rate", "hrv").forEach { type ->
            val rows = (0..10).map { index ->
                val date = today.minusDays((10-index).toLong())
                val unit = when(type) { "weight" -> "kg"; "hrv" -> "ms"; else -> "bpm" }
                val value = when(type) { "weight" -> 73.2 - index * 0.2; "hrv" -> 42.0 + index % 3; else -> 57.0 + index % 3 }
                """{"id":"$type$index","member_id":"mem-1","metric_type":"$type","measured_at":"${date}T08:00:00Z","value":$value,"unit":"$unit","canonical_value":$value,"canonical_unit":"$unit","canonical_status":"ready","canonical_version":1}"""
            }
            api.onQuery("families/$FAMILY_ID/measurements", mapOf("metric_type" to type), "[${rows.joinToString(",")}]")
        }
        val nights = listOf(444,426,414,384,408,372,408).mapIndexed { index, minutes ->
            """{"id":"sleep$index","member_id":"mem-1","night_of":"${today.minusDays((6-index).toLong())}","duration_min":$minutes}"""
        }
        api.on("families/$FAMILY_ID/sleep-entries", "[${nights.joinToString(",")}]")
    }
    @After fun teardown() { api.stop() }
    private fun render(theme: ThemeMode = ThemeMode.LIGHT, fontScale: Float = 1f, onSleep: (String)->Unit = {}) {
        val vm = testViewModel(api.repository())
        compose.renderScreen(theme = theme, widthDp = 412, heightDp = 892, fontScale = fontScale) {
            MeScreen(vm, testSession(), {}, {}, {}, {}, {}, {}, {}, {}, {}, {}, onOpenSleep = onSleep, today = today, hour = 14)
        }
        compose.awaitText("71.2  kg")
        compose.awaitText("Readiness")
        compose.awaitText("6h 48m  avg")
    }
    @Test fun `Me light matches compact health summary and keeps disclosure`() {
        var sleepOpened = false
        render(onSleep = { sleepOpened = true })
        compose.awaitText("Sumatriptan · 50 mg")
        compose.capture("screen-me")
        compose.onNodeWithText("Sleep").performClick()
        Assert.assertTrue(sleepOpened)
        compose.onNodeWithText("More about your health").performScrollTo().performClick()
        compose.awaitText("Pinned & recent metrics")
    }
    @Test fun `Me dark keeps readable summary`() {
        render(theme = ThemeMode.DARK)
        compose.awaitText("Sumatriptan · 50 mg")
        compose.capture("screen-me-dark")
    }
    @Test fun `Me large type keeps figures and rows intact`() {
        render(fontScale = 2f)
        compose.onNodeWithText("Latest vitals").performScrollTo()
        compose.capture("screen-me-large")
        compose.onNodeWithText("Sleep").performScrollTo()
        compose.capture("screen-me-large-vitals")
        compose.onNodeWithText("Vitamin D3 · 1000 IU").performScrollTo()
        compose.capture("screen-me-large-taking")
    }
    @Test fun `Me at 840 runs through the real shell and keeps the Today rail selected`() {
        val shellToday = LocalDate.of(2026, 9, 7)
        listOf("weight", "resting_heart_rate", "hrv").forEach { type ->
            val rows = (0..10).map { index ->
                val date = shellToday.minusDays((10 - index).toLong())
                val unit = when (type) { "weight" -> "kg"; "hrv" -> "ms"; else -> "bpm" }
                val value = when (type) { "weight" -> 73.2 - index * 0.2; "hrv" -> 42.0 + index % 3; else -> 57.0 + index % 3 }
                """{"id":"shell$type$index","member_id":"mem-1","metric_type":"$type","measured_at":"${date}T08:00:00Z","value":$value,"unit":"$unit","canonical_value":$value,"canonical_unit":"$unit","canonical_status":"ready","canonical_version":1}"""
            }
            api.onQuery("families/$FAMILY_ID/measurements", mapOf("metric_type" to type), "[${rows.joinToString(",")}]")
        }
        val nights = listOf(444, 426, 414, 384, 408, 372, 408).mapIndexed { index, minutes ->
            """{"id":"shell-sleep$index","member_id":"mem-1","night_of":"${shellToday.minusDays((6 - index).toLong())}","duration_min":$minutes}"""
        }
        api.on("families/$FAMILY_ID/sleep-entries", "[${nights.joinToString(",")}]")

        val vm = testViewModel(api.repository())
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            MainShell(
                vm,
                AuthState.LoggedIn(testSession()),
                foregroundServices = false,
                initialDestination = Dest.Me.route,
                homeToday = { shellToday },
                nowMillis = { java.time.Instant.parse("2026-09-07T09:00:00Z").toEpochMilli() },
            )
        }
        compose.awaitText("Maya Ellison")
        compose.awaitText("71.2  kg")
        compose.awaitText("Readiness")
        // TODAY, not More. This assertion used to pin the defect: Me sat in More's "General"
        // group, so the bar highlighted a tab that was not showing Me and did not list it
        // either. Me is Today's self view (More › System indexes it, and it lights Today).
        compose.waitUntil(20_000) {
            compose.onAllNodes(
                (hasText("Today") or hasContentDescription("Today")) and isSelectable() and isSelected(),
            ).fetchSemanticsNodes().size == 1
        }
        compose.onNodeWithText("Latest vitals").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Taking").performScrollTo().assertIsDisplayed()
        compose.capture("actual-shell-me-840")
    }

    @Test fun `Me never displays another member as the signed in profile`() {
        api.on("families/$FAMILY_ID/members", """[{"id":"relative","display_name":"Someone else"}]""")
        val vm = testViewModel(api.repository())
        compose.renderScreen { MeScreen(vm, testSession(), {}, {}, {}, {}, {}, {}, {}, {}, {}, {}, today=today, hour=14) }
        compose.awaitText("No personal profile is linked to this account.")
        compose.onNodeWithText("Someone else").assertDoesNotExist()
    }
    @Test fun `exact household and Me summaries bypass wrapped measurement fallback`() = kotlinx.coroutines.runBlocking {
        api.onQuery("families/$FAMILY_ID/measurements", mapOf("metric_type" to "blood_pressure"), """[
            {"id":"bp1","member_id":"mem-1","metric_type":"blood_pressure","unit":"mmHg","measured_at":"2026-09-05T08:00:00Z","value":130,"value2":80,"canonical_value":130,"canonical_unit":"mmHg","canonical_status":"ready","canonical_version":1,"canonical_value2":80},
            {"id":"bp2","member_id":"mem-1","metric_type":"blood_pressure","unit":"mmHg","measured_at":"2026-09-06T08:00:00Z","value":136,"value2":85,"canonical_value":136,"canonical_unit":"mmHg","canonical_status":"ready","canonical_version":1,"canonical_value2":85},
            {"id":"bp3","member_id":"mem-1","metric_type":"blood_pressure","unit":"mmHg","measured_at":"2026-09-07T08:00:00Z","value":142,"value2":88,"canonical_value":142,"canonical_unit":"mmHg","canonical_status":"ready","canonical_version":1,"canonical_value2":88}
        ]""")
        // A verdict needs the person's own complete pair, delivered by the summary policy.
        api.onSummaryPolicies(FAMILY_ID) { _, metric ->
            if (metric == "blood_pressure") testDelivered("mmHg", 90.0, 120.0, 60.0, 80.0, label = "Personal target") else null
        }
        val repo = api.repository()
        val live = repo.rawApi
        var wrappedMeasurementCalls = 0
        val wrapped = java.lang.reflect.Proxy.newProxyInstance(com.dossiermd.data.ApiService::class.java.classLoader,
            arrayOf(com.dossiermd.data.ApiService::class.java)) { _, method, args ->
            if(method.name == "measurements") {
                wrappedMeasurementCalls++
                throw java.io.IOException("A decimated vault snapshot cannot answer an exact query")
            }
            method.invoke(live, *(args ?: emptyArray()))
        }
        com.dossiermd.data.DossierMDRepository::class.java.getDeclaredField("api").apply { isAccessible = true }.set(repo, wrapped)
        val me = loadMeSummaryReadings(repo, FAMILY_ID, "mem-1", today)
        Assert.assertTrue(me.any { it.metric_type == "hrv" })
        // Today's blood-pressure check is the household's (Worth a look), read the same exact way.
        val household = loadHomeHouseholdSignals(
            repo, FAMILY_ID,
            listOf(com.dossiermd.data.MemberDto(id = "mem-1", display_name = "Maya Ellison", is_self = true)),
            today,
        )
        Assert.assertEquals("142/88", household.people.single().signal?.value)
        Assert.assertEquals(0, wrappedMeasurementCalls)
    }

}
