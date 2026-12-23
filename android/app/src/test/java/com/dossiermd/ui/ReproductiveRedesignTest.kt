package com.dossiermd.ui

import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.getUnclippedBoundsInRoot
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performTextInput
import androidx.compose.ui.test.isEnabled
import androidx.compose.ui.test.hasText
import com.dossiermd.ui.theme.ThemeMode
import com.google.gson.JsonParser
import java.time.LocalDate
import org.junit.After
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class ReproductiveRedesignTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private var clockMs = java.time.Instant.parse("2026-08-30T12:00:00Z").toEpochMilli()
    private var openedSleep: String? = null
    private val day = LocalDate.of(2026, 8, 30)

    @Before fun setup() {
        ActivePerson.memberId = null
        api = FakeApi()
        api.on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Maya Ellison","is_self":true,"sex":"female","birth_date":"2024-08-01"}]""")
        api.on("families/$FAMILY_ID/usage", """{"default_private":true}""")
        api.on("families/$FAMILY_ID/pregnancies", "[]")
        api.on("families/$FAMILY_ID/cycle-preference", """{"member_id":"mem-1","expected_cycle_length":28,"expected_period_length":5,"suppresses_ovulation":false}""")
        val starts = listOf("2026-05-24", "2026-06-21", "2026-07-19", "2026-08-16")
        val flowLogs = starts.flatMap { start -> (0..4).map { offset ->
            val d = LocalDate.parse(start).plusDays(offset.toLong())
            """{"id":"flow-$d","member_id":"mem-1","logged_on":"$d","flow":"medium","symptoms":[],"exclude_from_processing":true}"""
        } }
        val temperatures = (21..29).map { date ->
            """{"id":"temp-$date","member_id":"mem-1","logged_on":"2026-08-$date","bbt":${if (date < 27) 36.4 else 36.8},"symptoms":[],"exclude_from_processing":true}"""
        }
        api.on("families/$FAMILY_ID/cycle-logs", (flowLogs + temperatures).joinToString(prefix = "[", postfix = "]"))
        api.onMethod("families/$FAMILY_ID/cycle-logs", "POST", """{"id":"new-cycle","member_id":"mem-1","logged_on":"2026-08-30","flow":"light","symptoms":[],"exclude_from_processing":true}""")
        api.on("families/$FAMILY_ID/newborn-logs", """[
          {"id":"n1","member_id":"mem-1","kind":"nursing","started_at":"2026-08-30T09:00:00Z","side":"left"},
          {"id":"n2","member_id":"mem-1","kind":"bottle","started_at":"2026-08-30T07:00:00Z","ended_at":"2026-08-30T07:00:00Z","volume_ml":90},
          {"id":"n3","member_id":"mem-1","kind":"diaper","started_at":"2026-08-30T06:30:00Z","ended_at":"2026-08-30T06:30:00Z","diaper":"wet"},
          {"id":"n4","member_id":"mem-1","kind":"nursing","started_at":"2026-08-30T05:00:00Z","ended_at":"2026-08-30T05:18:00Z","side":"right"}
        ]""")
        api.onMethod("families/$FAMILY_ID/newborn-logs", "POST", """{"id":"new-born","member_id":"mem-1","kind":"bottle","started_at":"2026-08-30T12:00:00Z","volume_ml":120}""")
        api.on("families/$FAMILY_ID/measurements", canonicalReadingsJson("""[
          {"id":"w1","member_id":"mem-1","metric_type":"weight","value":11.5,"unit":"kg","measured_at":"2026-05-12T12:00:00Z","source":"manual"},
          {"id":"w2","member_id":"mem-1","metric_type":"weight","value":12.2,"unit":"kg","measured_at":"2026-08-12T12:00:00Z","source":"manual"},
          {"id":"h1","member_id":"mem-1","metric_type":"height","value":86,"unit":"cm","measured_at":"2026-08-12T12:00:00Z","source":"manual"}
        ]"""))
    }
    @After fun teardown() { api.stop(); DateFormatPrefs.clear(); ActivePerson.memberId = null }

    @Test fun cycleLightAndPrivateSave() {
        render("cycle", "screen-cycle-redesign")
        // "Symptoms" preselects nothing, so the flow chosen below is the only flow in the body.
        compose.onNodeWithText("Symptoms", substring = false).performClick()
        compose.onNodeWithText("Light", substring = false).performScrollTo().performClick()
        compose.waitUntil(10_000) {
            compose.onAllNodes(hasText("Save day", substring = false) and isEnabled()).fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithText("Save day", substring = false).performScrollTo().performClick()
        val body = awaitPost("cycle-logs")
        assertEquals("light", body["flow"].asString)
        assertTrue(body["exclude_from_processing"].asBoolean)
        assertEquals("2026-08-30", body["logged_on"].asString)
    }
    @Test fun cycleDark() = render("cycle", "screen-cycle-redesign-dark", ThemeMode.DARK)
    @Test fun cycleEnlarged() {
        render("cycle", "screen-cycle-redesign-large-text", scale = 2f)
        compose.onNodeWithText("Cycle insights", substring = false).performScrollTo()
        compose.capture("screen-cycle-redesign-large-text-calendar")
    }
    @Test fun pregnancyLightAndKickSave() {
        render("pregnancy", "screen-pregnancy-redesign")
        compose.onNodeWithText("Start & count first kick", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("Record a kick", substring = false).performScrollTo().performClick()
        compose.capture("screen-pregnancy-redesign-active-kicks")
        clockMs += 60_000
        compose.onNodeWithText("Finish & save", substring = false).performScrollTo().performClick()
        val body = awaitPost("pregnancy-logs")
        assertEquals("kick_session", body["kind"].asString)
        assertEquals(2, body["count"].asInt)
        assertEquals("2026-08-30T12:00:00Z", body["started_at"].asString)
        assertEquals("2026-08-30T12:01:00Z", body["ended_at"].asString)
    }
    @Test fun pregnancyDark() = render("pregnancy", "screen-pregnancy-redesign-dark", ThemeMode.DARK)
    @Test fun pregnancyEnlarged() {
        render("pregnancy", "screen-pregnancy-redesign-large-text", scale = 2f)
        compose.onNodeWithText("The \"5-1-1 rule\"", substring = true).performScrollTo()
        compose.capture("screen-pregnancy-redesign-large-text-tools")
    }
    @Test fun newbornLightBottleAndSleepNavigation() {
        render("newborn", "screen-newborn-redesign")
        compose.onNodeWithText("Sleep", substring = false).performClick()
        assertEquals("mem-1", openedSleep)
        compose.onNodeWithText("Feed", substring = false).performClick()
        compose.onNodeWithText("Bottle", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("Volume (ml)", substring = false).performTextInput("120")
        compose.onNodeWithText("Log", substring = false).performClick()
        val body = awaitPost("newborn-logs")
        assertEquals("bottle", body["kind"].asString)
        assertEquals(120.0, body["volume_ml"].asDouble, 0.0)
        assertEquals(body["started_at"].asString, body["ended_at"].asString)
    }
    @Test fun newbornDark() = render("newborn", "screen-newborn-redesign-dark", ThemeMode.DARK)
    @Test fun newbornEnlarged() {
        render("newborn", "screen-newborn-redesign-large-text", scale = 2f)
        val quickControls = listOf("Feed", "Nappy", "Sleep", "Pumping").map { label ->
            compose.onNodeWithText(label, substring = false).assertIsDisplayed().getUnclippedBoundsInRoot()
        }
        quickControls.forEach { bounds ->
            assertTrue("Quick-log control fits the phone viewport", bounds.left.value >= 0f && bounds.right.value <= 412f)
        }
        assertEquals(quickControls[0].top, quickControls[1].top)
        assertEquals(quickControls[2].top, quickControls[3].top)
        assertTrue("Quick log remains two rows at double text", quickControls[0].bottom <= quickControls[2].top)
        compose.onNodeWithText("Sleep", substring = false).performClick()
        assertEquals("mem-1", openedSleep)
        compose.onNodeWithText("Pumping", substring = false).performClick()
        compose.captureDialog("screen-newborn-redesign-pump-large-text")
    }
    @Test fun growthLightMetricAndReference() {
        render("growth", "screen-growth-redesign")
        compose.onNodeWithText("Height", substring = false).performClick()
        compose.shows("86.0 cm")
        compose.onNodeWithText("Reference settings", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("Boys", substring = false).performScrollTo().performClick()
        compose.shows("The shaded band is the 3rd–97th percentile")
    }
    @Test fun growthDark() = render("growth", "screen-growth-redesign-dark", ThemeMode.DARK)
    @Test fun growthEnlarged() {
        render("growth", "screen-growth-redesign-large-text", scale = 2f)
        compose.onNodeWithText(fmtDate("2026-05-12"), substring = true).performScrollTo()
        compose.capture("screen-growth-redesign-large-text-readings")
    }

    private fun render(route: String, name: String, theme: ThemeMode = ThemeMode.LIGHT, scale: Float = 1f) {
        val child = route == "newborn" || route == "growth"
        val birth = if (route == "newborn") "2026-08-01" else if (child) "2024-08-01" else "1994-08-01"
        api.on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"${if (child) "Theo" else "Maya"} Ellison","is_self":true,"sex":"${if (child) "male" else "female"}","birth_date":"$birth"}]""")
        if (route == "pregnancy") {
            api.on("families/$FAMILY_ID/pregnancies", """[{"id":"preg-1","member_id":"mem-1","last_period_date":"${day.minusDays(171)}","started_on":"${day.minusDays(171)}","active":true}]""")
            val contractions = listOf("10:00:00" to "10:00:48", "10:11:00" to "10:11:48", "10:22:00" to "10:22:48", "10:33:00" to "10:33:48")
            api.on("families/$FAMILY_ID/pregnancy-logs", contractions.mapIndexed { i, times ->
                """{"id":"contraction-$i","pregnancy_id":"preg-1","member_id":"mem-1","kind":"contraction","started_at":"2026-08-30T${times.first}Z","ended_at":"2026-08-30T${times.second}Z"}"""
            }.joinToString(prefix = "[", postfix = "]"))
            api.onMethod("families/$FAMILY_ID/pregnancy-logs", "POST", """{"id":"kick-1","pregnancy_id":"preg-1","member_id":"mem-1","kind":"kick_session","started_at":"2026-08-30T12:00:00Z","count":2}""")
        }
        val repo = api.repository()
        val session = testSession(format = AccountFormatPreferences(country = "US", timezone = "UTC"))
        val vm = compose.loggedInTestViewModel(repo, session)
        // No `below`: Reproductive health is dissolved into four Trends rows of their own, so the shell
        // gives none of these screens a row of sub-views (and the Track pill row is gone).
        assertEquals(emptyList<HubChild>(), activeHubChildren(route) { true })
        compose.renderScreen(heightDp = 900, theme = theme, fontScale = scale) {
            when (route) {
                "cycle" -> CycleScreen(vm, session, currentDay = day.toString())
                "pregnancy" -> PregnancyScreen(repo, session, currentDay = day.toString(), nowMillis = { clockMs })
                "newborn" -> NewbornScreen(repo, session, onOpenSleep = { openedSleep = it }, nowMillis = { clockMs })
                "growth" -> GrowthScreen(repo, session)
            }
        }
        compose.awaitText(when (route) {
            "cycle" -> "Day 15"; "pregnancy" -> "week 24 of 40"; "newborn" -> "90 ml"; else -> "12.2 kg"
        })
        if (route == "pregnancy") compose.awaitText("4 within 2h of the latest contraction")
        if (route == "growth") {
            // The light/dark/2× goldens preserve independent reading dots, while these
            // assertions retain the accessible latest reading and honest supported band.
            compose.onNodeWithContentDescription(
                "Weight-for-age for male. Latest 12.2 kg, around the 49th percentile.",
            ).assertExists()
            compose.onNodeWithText(
                "The shaded band is the 3rd–97th percentile. Percentiles describe a population, not a target.",
            ).assertExists()
        }
        compose.capture(name)
    }

    private fun awaitPost(suffix: String): com.google.gson.JsonObject {
        val path = "families/$FAMILY_ID/$suffix"
        compose.waitUntil(timeoutMillis = 10_000) { api.requestBodies.any { it.first == "POST" && it.second == path } }
        return JsonParser.parseString(api.requestBodies.last { it.first == "POST" && it.second == path }.third).asJsonObject
    }
}
