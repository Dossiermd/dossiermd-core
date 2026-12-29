package com.dossiermd.ui

import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.MemberDto
import com.dossiermd.data.SupplementCreate
import com.dossiermd.data.SupplementOut
import com.dossiermd.data.SupplementSpanOut
import com.google.gson.JsonObject
import com.google.gson.JsonParser
import okhttp3.RequestBody
import okio.Buffer
import org.junit.After
import org.junit.Assert.*
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.LocalDate
import java.time.temporal.ChronoUnit

/** TWIN: web lib/regimenCreation.test.ts and AddSupplementDialog.test.tsx "dose and course choices"
 *  ↔ iOS RegimenCreationTests.swift — the same literal vectors and the same form rules. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class RegimenCreationTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi

    @Before fun setup() { api = FakeApi(); ActivePerson.memberId = "mem-1"; OfflineState.markOnline() }
    @After fun close() { api.stop(); ActivePerson.memberId = null; OfflineState.markOnline() }

    @Test fun regimenDoseVectors() {
        listOf(
            Triple("2,5", " mg ", false) to RegimenDose(2.5, "mg"),
            Triple("0.0001", "drops", false) to RegimenDose(0.0001, "drops"),
            Triple("", "", true) to RegimenDose(null, null),
            Triple("", "", false) to null,
            Triple("5", "", false) to null,
            Triple("", "mg", false) to null,
            Triple("0", "mg", false) to null,
            Triple("-1", "mg", false) to null,
            Triple("1e3", "mg", false) to null,
            Triple("NaN", "mg", false) to null,
        ).forEach { (input, expected) ->
            assertEquals("$input", expected, regimenDose(input.first, input.second, input.third))
        }
    }

    @Test fun courseDaysVectors() {
        listOf(
            "7" to 7, " 14 " to 14, "1" to 1, "9999" to 9999,
            "" to null, "0" to null, "-1" to null, "+7" to null, "7.5" to null, "1e1" to null,
            "10000" to null, "٧" to null, "seven" to null,
        ).forEach { (raw, expected) -> assertEquals("'$raw'", expected, parseCourseDays(raw)) }
    }

    @Test fun aCourseStartedAgainVectors() {
        listOf(
            Triple("2026-06-01", "2026-06-07", "7"), Triple("2026-06-01", "2026-06-01", "1"), Triple("2026-02-27", "2026-03-01", "3"),
            Triple("2026-06-01", "2026-05-31", ""), Triple(null, "2026-06-07", ""), Triple("2026-06-01", null, ""),
        ).forEach { (started, ended, days) -> assertEquals("$started to $ended", days, courseLength(started, ended)) }
        assertEquals("2027-01-03", restartedCourseEnd("2026-06-01", "2026-12-28", 7))
        assertEquals("2026-12-28", restartedCourseEnd(null, "2026-12-28", 1))
        // Its planned start is still ahead.
        assertEquals("2027-01-16", restartedCourseEnd("2027-01-10", "2026-12-28", 7))
    }

    private fun field(label: String) = compose.onNode(hasSetTextAction() and hasText(label, substring = false))
    private fun notKnown() = compose.onNodeWithContentDescription(DOSE_NOT_KNOWN)
    private fun save(text: String) = compose.onNode(hasText(text, substring = false) and hasClickAction())

    private fun add(onDraft: (SupplementCreate) -> Unit) {
        val repo = api.repository()
        compose.renderScreen {
            AddSupplementDialog(
                repo, FAMILY_ID, "mem-1", listOf(MemberDto("mem-1", "Robin")), {}, "medication", false,
                { false }, {}, {}, onDraft = onDraft,
            )
        }
        compose.onNodeWithText("Custom", substring = false).performClick()
        field("Name").performTextInput("Metformin")
    }

    @Test fun addIsHeldUntilTheDoseIsWholeOrMarkedNotKnown() {
        var body: SupplementCreate? = null
        add { body = it }
        notKnown().performScrollTo().assertIsOff()
        compose.onNodeWithText(REGIMEN_DOSE_PROMPT).assertExists()
        save("Add medication").assertIsNotEnabled()
        field("Dose").performScrollTo().performTextInput("500")
        save("Add medication").assertIsNotEnabled()
        compose.pickDoseUnit("mg")
        save("Add medication").assertIsEnabled()
        compose.onNodeWithText(REGIMEN_DOSE_PROMPT).assertDoesNotExist()
        field("Dose").performScrollTo().performTextReplacement("0")
        save("Add medication").assertIsNotEnabled()
        // "Not known" clears and holds both fields.
        compose.toggleDoseNotKnown()
        compose.onNodeWithContentDescription("Dose").assertIsNotEnabled()
        compose.onNode(hasText("mg", substring = false) and isSelectable()).assertIsNotSelected().assertIsNotEnabled()
        save("Add medication").performClick()
        compose.waitForIdle()
        assertNull(body!!.dose); assertNull(body!!.dose_unit)
    }

    @Test fun aCourseNeedsAWholeNumberOfDays() {
        var body: SupplementCreate? = null
        add { body = it }
        compose.toggleDoseNotKnown()
        compose.onNodeWithText("Course", substring = false).performScrollTo().performClick()
        for (raw in listOf("", "0", "7.5", "1e1", "10000")) {
            field("Course length (days)").performScrollTo().performTextReplacement(raw)
            compose.onNodeWithText(COURSE_DAYS_REQUIRED).assertExists()
            save("Add medication").assertIsNotEnabled()
        }
        field("Course length (days)").performTextReplacement("7")
        compose.onNodeWithText(COURSE_DAYS_REQUIRED).assertDoesNotExist()
        save("Add medication").performClick()
        compose.waitForIdle()
        assertTrue(body!!.is_course)
        assertEquals(6, ChronoUnit.DAYS.between(LocalDate.parse(body!!.started_on), LocalDate.parse(body!!.ended_on)))
    }

    private fun item(dose: Double?, unit: String?) =
        SupplementOut(id = "s1", member_id = "mem-1", kind = "medication", name = "Metformin", dose = dose, dose_unit = unit)

    @Test fun anUntouchedOldDoseIsLeftOutOfAnUnrelatedEdit() {
        val cases = listOf<Pair<Double?, String?>>(500.0 to null, null to "mg", 0.0 to "mg")
        val scenario = mutableStateOf(0)
        var saved: JsonObject? = null
        compose.renderScreen { key(scenario.value) {
            val (dose, unit) = cases[scenario.value]
            EditSupplementDialog(item(dose, unit), "Robin", false, {}, {
                val buffer = Buffer(); it.writeTo(buffer); saved = JsonParser.parseString(buffer.readUtf8()).asJsonObject
            })
        } }
        for (index in cases.indices) {
            compose.runOnIdle { saved = null; scenario.value = index }
            field("Name").performTextReplacement("Renamed")
            save("Save changes").performClick()
            compose.runOnIdle {
                assertEquals("Renamed", saved!!["name"].asString)
                assertFalse("${cases[index]}: $saved", saved!!.has("dose") || saved!!.has("dose_unit"))
            }
        }
    }

    @Test fun anItemSavedWithoutADoseOpensAsNotKnown() {
        compose.renderScreen { EditSupplementDialog(item(null, null), "Robin", false, {}, {}) }
        notKnown().performScrollTo().assertIsOn()
        save("Save changes").assertIsEnabled()
    }

    @Test fun aCourseStartedAgainCountsFromItsNewStart() {
        var sent: RequestBody? = null
        val spans = listOf(SupplementSpanOut("2026-12-20"), SupplementSpanOut("2026-12-01", "2026-12-05"))
        compose.renderScreen {
            EditSupplementDialog(item(500.0, "mg").copy(is_course = true, started_on = "2026-12-01", spans = spans),
                "Robin", false, {}, { sent = it })
        }
        field("Course length (days)").performScrollTo().performTextReplacement("7")
        save("Save changes").performClick()
        val body = Buffer().also { sent!!.writeTo(it) }.readUtf8()
        assertTrue(body, body.contains("\"ended_on\":\"2026-12-26\""))
        assertEquals("2026-12-01", courseStart("2026-12-01", emptyList()))
        assertNull(courseStart(null, null))
    }

    @Test fun anOldCourseWithoutAnEndIsHeldUntilItGetsALengthOrBecomesOngoing() {
        compose.renderScreen {
            EditSupplementDialog(item(500.0, "mg").copy(is_course = true, started_on = "2026-01-01"), "Robin", false, {}, {})
        }
        compose.onNodeWithText(COURSE_DAYS_REQUIRED).assertExists()
        save("Save changes").assertIsNotEnabled()
        compose.onNodeWithText("Ongoing", substring = false).performScrollTo().performClick()
        save("Save changes").assertIsEnabled()
    }
}
