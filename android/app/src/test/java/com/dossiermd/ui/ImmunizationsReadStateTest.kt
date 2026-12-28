package com.dossiermd.ui

import androidx.compose.runtime.*
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.*
import com.dossiermd.ui.theme.ThemeMode
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.LocalDate

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [35], application = android.app.Application::class)
class ImmunizationsReadStateTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val day = LocalDate.of(2026, 9, 1)
    private val now = 1788249120000L
    private val members = """[{"id":"mem-1","display_name":"Robert Ellison","birth_date":"2019-01-01","is_self":true}]"""
    private val doses = """[{"id":"imm-1","member_id":"mem-1","vaccine_code":"hepb","dose_number":1,"given_on":"2026-08-01"}]"""
    @Before fun setup() {
        api = FakeApi().on("$base/members", members).on("$base/immunizations", doses)
    }
    @After fun teardown() { api.stop() }
    private fun render(theme: ThemeMode = ThemeMode.LIGHT, scale: Float = 1f, role: String = "owner") {
        val repo = api.repository()
        compose.renderScreen(theme = theme, fontScale = scale) {
            ImmunizationsScreen(repo, testSession(role = role), "mem-1", day, { now })
        }
    }
    /** The list lands and grows while its reads settle, so try until the row can be reached. */
    private fun scrollTo(row: SemanticsMatcher) = compose.waitUntil(20_000) {
        runCatching { compose.onNode(hasScrollToIndexAction()).performScrollToNode(row) }.isSuccess
    }
    @Test fun pendingDosesShowRealSkeletonAndNoDerivedSchedule() {
        api.on("$base/immunizations", doses, bodyDelayMs = 1800)
        render()
        compose.onNodeWithContentDescription("Loading immunisations").assertExists()
        compose.onNodeWithText("Schedule details & record a dose").assertDoesNotExist()
        compose.onNodeWithText("Overdue").assertDoesNotExist()
        compose.capture("immunisations-loading")
        compose.awaitText("Schedule details & record a dose")
        compose.shows("Hepatitis B")
    }
    @Test fun failedReadHasActionableErrorAndRetryRestoresRealDoses() {
        api.on("$base/immunizations", "{}", 503)
        render()
        compose.awaitText("Could not load immunisations")
        compose.onNodeWithText("Schedule details & record a dose").assertDoesNotExist()
        compose.onNodeWithText("Overdue").assertDoesNotExist()
        // No golden: the failed-read card prints the attempt's wall-clock time ("HTTP 503 · 2:04 AM", from
        // System.currentTimeMillis in the read state), which a test cannot pin, so a capture would change on
        // every run. Tracked as an issue: capture once the read card takes an injectable clock.
        api.on("$base/immunizations", doses)
        compose.onNodeWithText("Try again").performClick()
        compose.awaitText("Schedule details & record a dose")
        compose.shows("Hepatitis B")
    }
    @Test fun membersFailureDoesNotPretendBirthDateOrPersonMissingAtTwoTimesText() {
        api.on("$base/members", "{}", 503)
        render(ThemeMode.DARK, 2f)
        compose.awaitText("Could not load immunisations")
        compose.onNodeWithText("Add a person to start tracking.").assertDoesNotExist()
        // No golden: the failed-read card prints the attempt's wall-clock time ("HTTP 503 · 2:04 AM", from
        // System.currentTimeMillis in the read state), which a test cannot pin, so a capture would change on
        // every run. Tracked as an issue: capture once the read card takes an injectable clock.
        api.on("$base/members", members)
        compose.onNodeWithText("Try again").performScrollTo().performClick()
        compose.awaitText("Schedule details & record a dose")
    }
    @Test fun successfulEmptyRecordsStillDeriveTheValidSchedule() {
        api.on("$base/immunizations", "[]")
        render(role = "viewer")
        compose.awaitText("Schedule details & record a dose")
        compose.onNodeWithText("Could not load immunisations").assertDoesNotExist()
        compose.onNodeWithText("Schedule details & record a dose").assertIsDisplayed().performClick()
        compose.awaitText("No doses recorded yet.")
        compose.onNodeWithContentDescription("Delete dose").assertDoesNotExist()
    }
    @Test fun anAdultWithNoRecordsHasNoOverdueDosesAndCanSaveOneWithoutADate() {
        val path = "$base/immunizations"
        api.on("$base/members", members.replace("2019-01-01", "1980-01-01")).on(path, "[]")
            .onMethod(path, "POST", """{"id":"imm-1","member_id":"mem-1","vaccine_code":"mmr","dose_number":1,"given_on":null}""", statusCode = 201)
        render()
        compose.awaitText("Schedule details & record a dose")
        compose.onNodeWithText("Needs attention", ignoreCase = true).assertDoesNotExist()
        compose.onAllNodesWithText("Overdue").assertCountEquals(0)
        compose.onAllNodesWithText("No record").onFirst().assertExists()
        compose.onNodeWithText("Schedule details & record a dose").performClick()
        val action = hasContentDescription("MMR (measles, mumps, rubella), 12–15 months: $HAD_IT_DATE_UNKNOWN")
        compose.waitUntil(20_000) {
            runCatching { compose.onNode(hasScrollToIndexAction()).performScrollToNode(action) }.isSuccess
        }
        api.on(path, """[{"id":"imm-1","member_id":"mem-1","vaccine_code":"mmr","dose_number":1,"given_on":null}]""")
        compose.onNode(action).performClick()
        compose.waitUntil(20_000) { api.requests.any { it.startsWith("POST ") } }
        val sent = com.google.gson.JsonParser.parseString(api.requestBodies.single { it.first == "POST" }.third).asJsonObject
        Assert.assertEquals("mmr", sent["vaccine_code"].asString)
        Assert.assertEquals(1, sent["dose_number"].asInt)
        Assert.assertTrue("no date may be invented", sent["given_on"]?.isJsonNull ?: true)
        compose.settleFakeApi() // the reread; a search of the old list is slow and finds nothing
        compose.waitUntil(20_000) {
            runCatching { compose.onNode(hasScrollToIndexAction()).performScrollToNode(hasText("Given, date unknown")) }.isSuccess
        }
        compose.onNode(action).assertDoesNotExist()
    }
    @Test fun aScheduledDoseSaysWhenItIsDueAndTheSummaryNamesTheNextOne() {
        api.on("$base/immunizations", doses.replace("2026-08-01", "2019-01-01"))
        render()
        compose.awaitText("Next: Hepatitis B dose 2, due ${fmtDate("2019-02-01")}")
        compose.onAllNodesWithText("Dose 2 · 1–2 months · due ${fmtDate("2019-02-01")}", substring = true).onFirst().assertExists()
        compose.onNodeWithText("Schedule details & record a dose").performClick()
        compose.awaitText("Next: Hepatitis B dose 2, due ${fmtDate("2019-02-01")}")
        scrollTo(hasText("1–2 months · due ${fmtDate("2019-02-01")}"))
    }
    @Test fun withNoDateOfBirthNoDoseIsNextOrDated() {
        api.on("$base/members", members.replace(""""birth_date":"2019-01-01",""", ""))
        render()
        compose.awaitText("Add this person's date of birth (on their profile) to see which vaccines are due or overdue by age.")
        compose.onAllNodesWithText("Next:", substring = true).assertCountEquals(0)
        compose.onAllNodesWithText("· due ", substring = true).assertCountEquals(0)
    }
    @Test fun aRecordedDoseShowsItsProviderLotAndSite() {
        api.on("$base/immunizations", doses.replace("}]", ""","provider":"City Clinic","lot":"A12","site":"left arm"}]"""))
        render()
        compose.awaitText("Schedule details & record a dose")
        scrollTo(hasText("Dose 1 · City Clinic · lot A12 · left arm"))
        compose.onNodeWithText("Schedule details & record a dose").performClick()
        scrollTo(hasText("City Clinic · lot A12 · left arm"))
    }
    @Test fun markingADoseGivenAsksForItsDateAndSendsTheChosenOne() {
        val path = "$base/immunizations"
        render()
        compose.awaitText("Schedule details & record a dose")
        compose.onNodeWithText("Schedule details & record a dose").performClick()
        val mark = hasContentDescription("Record Hepatitis B dose 2 as given")
        scrollTo(mark)
        compose.onNode(mark).performClick()
        compose.awaitText("When was this dose given?")
        val picker = hasContentDescription("Date given picker") and hasAnyAncestor(isDialog())
        compose.onNode(picker).assert(hasStateDescription(fmtDate("2026-09-01")))
        Assert.assertTrue("nothing is saved before the date is confirmed", api.requests.none { it.startsWith("POST ") })
        compose.onNode(picker).performClick()
        compose.onNodeWithText("Wednesday, September 2, 2026").assertIsNotEnabled()
        compose.onNodeWithContentDescription("Change to previous month").performClick()
        compose.onNodeWithText("Monday, August 31, 2026").performClick()
        compose.onNodeWithText("OK").performClick()
        compose.onNode(picker).assert(hasStateDescription(fmtDate("2026-08-31")))
        // A refused dose opens again on the chosen date, never back on today.
        api.onMethod(path, "POST", """{"detail":"refused"}""", statusCode = 422)
        compose.onNode(hasText("Record dose") and hasAnyAncestor(isDialog())).performClick()
        compose.waitUntil(20_000) { api.requests.any { it.startsWith("POST ") } }
        compose.settleFakeApi()
        scrollTo(mark)
        compose.onNode(mark).performClick()
        compose.onNode(picker).assert(hasStateDescription(fmtDate("2026-08-31")))
        api.onMethod(path, "POST", """{"id":"imm-2","member_id":"mem-1","vaccine_code":"hepb","dose_number":2,"given_on":"2026-08-31"}""", statusCode = 201)
        compose.onNode(hasText("Record dose") and hasAnyAncestor(isDialog())).performClick()
        compose.waitUntil(20_000) { api.requests.count { it.startsWith("POST ") } == 2 }
        val sent = com.google.gson.JsonParser.parseString(api.requestBodies.last { it.first == "POST" }.third).asJsonObject
        Assert.assertEquals(listOf("hepb", "2", "2026-08-31"), listOf("vaccine_code", "dose_number", "given_on").map { sent[it].asString })
        compose.onNodeWithText("When was this dose given?").assertDoesNotExist()
    }
    @Test fun theBrandIsSentAndNeverCarriesOverToTheNextDose() {
        api.onMethod("$base/immunizations", "POST", """{"id":"imm-2","member_id":"mem-1","vaccine_code":"rv","dose_number":1,"brand":"Rotarix"}""", statusCode = 201)
        render()
        compose.awaitText("Schedule details & record a dose")
        compose.onNodeWithText("Schedule details & record a dose").performClick()
        compose.onNodeWithText("Brand (optional)").assertDoesNotExist()
        compose.onAllNodesWithText("Rotavirus").onFirst().performClick()
        compose.awaitText("Brand (optional)")
        repeat(2) {
            if (it == 0) compose.onNodeWithText("Rotarix").performClick()
            scrollTo(hasText("Record dose"))
            compose.onNodeWithText("Record dose").performClick()
            compose.waitUntil(20_000) { api.requests.count { r -> r.startsWith("POST ") } == it + 1 }
            compose.settleFakeApi()
        }
        val sent = api.requestBodies.filter { it.first == "POST" }
            .map { com.google.gson.JsonParser.parseString(it.third).asJsonObject["brand"]?.takeUnless { b -> b.isJsonNull }?.asString }
        Assert.assertEquals(listOf("Rotarix", null), sent)
    }
    @Test fun aDoseWithNoKnownDateIsRecordedWithoutOne() {
        api.onMethod("$base/immunizations", "POST", """{"id":"imm-2","member_id":"mem-1","vaccine_code":"hepb","dose_number":1}""", statusCode = 201)
        render()
        compose.awaitText("Schedule details & record a dose")
        compose.onNodeWithText("Schedule details & record a dose").performClick()
        scrollTo(hasText("Date unknown"))
        compose.onNodeWithText("Date unknown").performClick()
        compose.onNodeWithText("Date unknown").assertDoesNotExist()
        scrollTo(hasText("Record dose"))
        compose.onNodeWithText("Record dose").performClick()
        compose.waitUntil(20_000) { api.requests.any { it.startsWith("POST ") } }
        val sent = com.google.gson.JsonParser.parseString(api.requestBodies.last { it.first == "POST" }.third).asJsonObject
        Assert.assertEquals("hepb", sent["vaccine_code"].asString)
        Assert.assertTrue("no date is made up", sent["given_on"]?.isJsonNull != false)
    }
    @Test fun someoneWhoHasDiedShowsRecordedDosesAndNoSchedule() {
        // Born in 2019 with one dose: alive, this person has overdue vaccines.
        api.on("$base/members", members.replace("\"is_self\":true", "\"is_deceased\":true,\"deceased_on\":\"2024-01-01\""))
        render()
        compose.awaitText("Robert Ellison has died.")
        fun nothingPlanned() {
            for (gone in listOf("Overdue", "Due now", "Upcoming", "Needs attention", "Full schedule"))
                compose.onAllNodesWithText(gone, ignoreCase = true).assertCountEquals(0)
            compose.onAllNodesWithText("general routine guide", substring = true).assertCountEquals(0)
        }
        nothingPlanned()
        compose.shows("Hepatitis B")
        compose.onNodeWithText("Dose details & record a dose").performClick()
        compose.awaitText("Record a dose")
        nothingPlanned()
        compose.onNode(hasScrollToIndexAction()).performScrollToNode(hasContentDescription("Delete Hepatitis B dose"))
        compose.onAllNodesWithContentDescription("as given", substring = true).assertCountEquals(0)
    }
    @Test fun skippingTheFirstRunCardShowsTheScheduleEvenWhenTheAnswerCannotBeSaved() {
        api.on("$base/immunizations", "[]")
        val marked = mutableListOf<String>()
        val repo = api.repository()
        // The session never learns of the answer, as when it is given offline.
        compose.renderScreen { ImmunizationsScreen(repo, testSession(), "mem-1", day, { now }, onMarkOnboarding = { marked += it }) }
        compose.awaitText("Skip for now")
        compose.onNodeWithText("Skip for now").performClick()
        compose.awaitText("Schedule details & record a dose")
        compose.onNodeWithText("Skip for now").assertDoesNotExist()
        Assert.assertEquals(listOf("skipped"), marked)
    }
    @Test fun theFirstRunCardOpensTheRecordFormAndIsNeverOfferedForSomeoneWhoHasDied() {
        api.on("$base/immunizations", "[]")
        val marked = mutableListOf<String>()
        var member by mutableStateOf("mem-1")
        api.on("$base/members", """[{"id":"mem-1","display_name":"Robert","birth_date":"2019-01-01"},{"id":"mem-2","display_name":"Ada","is_deceased":true}]""")
        val repo = api.repository()
        compose.renderScreen {
            ImmunizationsScreen(repo, testSession(), member, day, { now }, onMarkOnboarding = { marked += it })
        }
        compose.awaitText("Skip for now")
        compose.onNodeWithText("Full schedule", ignoreCase = true).assertDoesNotExist()
        compose.onNodeWithText("Schedule details & record a dose").assertDoesNotExist()
        compose.onNodeWithText("Record a dose").performClick()
        compose.awaitText("Hide dose details")
        Assert.assertEquals(listOf("done"), marked)
        compose.runOnIdle { member = "mem-2" }
        compose.awaitText("Ada has died.")
        compose.onNodeWithText("Skip for now").assertDoesNotExist()
        compose.shows("No doses recorded yet.")
    }
    @Test fun identityChangeClearsOldClinicalDataBeforeNewResponse() {
        var member by mutableStateOf("mem-1")
        api.on("$base/members", """[{"id":"mem-1","display_name":"Robert","birth_date":"2019-01-01"},{"id":"mem-2","display_name":"Maya","birth_date":"2020-01-01"}]""")
        api.onQuery("$base/immunizations", mapOf("member_id" to "mem-1"), doses.replace("hepb", "private-marker"))
        api.onQuery("$base/immunizations", mapOf("member_id" to "mem-2"), "[]")
        val repo = api.repository()
        compose.renderScreen { ImmunizationsScreen(repo, testSession(), member, day, { now }) }
        compose.awaitText("Schedule details & record a dose")
        compose.onNode(hasScrollToIndexAction()).performScrollToKey("recorded/row/0")
        compose.onNodeWithText("private-marker").assertIsDisplayed()
        api.on("$base/immunizations", "[]", bodyDelayMs = 1500)
        compose.runOnIdle { member = "mem-2" }
        compose.onNodeWithText("private-marker").assertDoesNotExist()
        compose.onNodeWithContentDescription("Loading immunisations").assertExists()
        compose.awaitText("Schedule details & record a dose")
        compose.onNodeWithText("private-marker").assertDoesNotExist()
    }
}
