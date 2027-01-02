package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.LocalRippleConfiguration
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import com.dossiermd.security.VaultCustody
import com.dossiermd.ui.theme.DossierMDTheme
import com.dossiermd.ui.theme.ThemeMode
import com.google.gson.Gson
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.LocalDate

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class ClinicalDiaryRedesignTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val gson = Gson()
    private val day = LocalDate.of(2026, 9, 6)
    private val base = "families/$FAMILY_ID"
    private val cycle = TreatmentCycleOut("cycle", "mem-1", "2026-08-10", 14, 6, "active", "Adalimumab", exclude_from_processing = true)
    @Before fun setup() {
        ActivePerson.memberId = "mem-1"
        api = FakeApi()
        member()
        VaultCustody.storeJournalKey("user-1", ByteArray(32) { 9 })
        api.on("$base/journal-entries", gson.toJson(listOf(
            sealedEntry("entry", day, "A quiet walk after breakfast helped today.", 4, listOf("outdoors")),
            sealedEntry("yesterday", day.minusDays(1), "Rested well.", 3))))
        api.on("$base/sleep-entries", "[]")
        api.on("$base/records", "[]")
        api.on("$base/episodes", gson.toJson(listOf(
            EpisodeOut("ongoing", "mem-1", "2026-09-06T08:00:00Z", kind="migraine", severity=6),
            EpisodeOut("older", "mem-1", "2026-08-14T08:00:00Z", "2026-08-14T11:00:00Z", "migraine", 4, "Rest helped"),
            EpisodeOut("spring", "mem-1", "2026-05-04T08:00:00Z", "2026-05-04T09:00:00Z", "migraine", null))))
        api.on("$base/treatment-cycles", gson.toJson(listOf(cycle)))
        val def = QuestionnaireDefOut("phq9", "Depression · PHQ-9", "PHQ-9", "mental_health", "Symptoms over the last two weeks.", "Choose one answer for each question.", disclaimer="Screening aid, not a diagnosis.", citation="PHQ-9", max_score=27,
            questions=listOf(QuestionnaireQuestionOut("q9", "Thoughts of self-harm", listOf(QuestionnaireOptionOut("Not at all",0),QuestionnaireOptionOut("Nearly every day",3)))),
            bands=listOf(QuestionnaireBandOut(0,4,"Minimal symptoms","none"),QuestionnaireBandOut(5,27,"More symptoms","moderate")))
        api.on("$base/questionnaire-catalog", gson.toJson(QuestionnaireCatalogOut(listOf(def), CrisisResourcesOut("GB",listOf(CrisisLineOut("Samaritans", "116 123", "24 hours")),"https://findahelpline.com","Call emergency services if you are in immediate danger."))))
        assessment(false)
        api.on("$base/measurements", gson.toJson(listOf(
            MeasurementOut("mood", "mem-1", "other", "", "2026-09-06T08:00:00Z", 7.0, custom_metric="mood"),
            MeasurementOut("stress", "mem-1", "other", "", "2026-09-06T08:00:00Z", 3.0, custom_metric="stress"))))
    }
    /** The author's own words, sealed as the app saves them. */
    private fun sealedEntry(id: String, date: LocalDate, text: String, mood: Int, tags: List<String> = emptyList()) =
        JournalEntryOut(id, "mem-1", date.toString(), "", mood, tags,
            encrypted_text = VaultCustody.encryptJournalText("user-1", date.toString(), text, FAMILY_ID, "mem-1"), author_user_id = "user-1")
    private fun member(user: String? = "user-1", visibility: String = "private", delay: Long = 0) {
        api.on("$base/members", """[{"id":"mem-1","display_name":"Maya Ellison","user_id":${user?.let { "\"$it\"" } ?: "null"},"journal_visibility":"$visibility"}]""", bodyDelayMs=delay)
    }
    private fun assessment(flag: Boolean) {
        val flags = if(flag) listOf(AssessmentFlagOut("q9","severe","Self-harm thoughts","Please seek help now.",true)) else emptyList()
        api.on("$base/assessments",gson.toJson(listOf(AssessmentOut("a", "mem-1", "phq9", day.toString(),3,27,"Minimal symptoms",if(flag) "severe" else "none","none",flags,mapOf("q9" to 3),created_at="2026-09-06T08:00:00Z"))))
    }
    @After fun teardown() { api.stop(); ActivePerson.memberId=null; VaultCustody.clearAll() }
    @OptIn(ExperimentalMaterial3Api::class)
    private fun render(view: String, dark: Boolean=false, large: Boolean=false, role: String="owner", contrast: Boolean=false, steadyState: Boolean=false, initialTakeKey: String? = null) {
        val repo=api.repository()
        compose.renderScreen(widthDp=412,heightDp=892,theme=if(dark) ThemeMode.DARK else ThemeMode.LIGHT,fontScale=if(large) 2f else 1f,
            trailing = { PersonChip(repo,FAMILY_ID,listOf(MemberDto("mem-1","Maya Ellison")),selectedId="mem-1") }) {
            DossierMDTheme(mode = if(dark) ThemeMode.DARK else ThemeMode.LIGHT, highContrast = contrast) {
            CompositionLocalProvider(LocalRippleConfiguration provides if (steadyState) null else LocalRippleConfiguration.current) {
            when(view) {
                "journal" -> JournalScreen(repo,testSession(role=role),todayDate=day)
                "episodes" -> EpisodesScreen(repo,testSession(role=role),todayDate=day)
                "assessments" -> AssessmentsScreen(repo,testSession(role=role),todayDate=day,initialTakeKey=initialTakeKey)
                "treatments" -> TreatmentScreen(repo,testSession(role=role),todayDate=day)
            }
            }
            }
        }
    }
    @Test fun journalLight() { render("journal"); compose.awaitText("A quiet walk after breakfast helped today."); compose.capture("screen-journal-redesign") }
    @Test fun journalDarkLarge() { render("journal",true,true); compose.awaitText("A quiet walk after breakfast helped today."); compose.capture("screen-journal-redesign-large"); compose.onNodeWithText("Who can see this").performClick(); compose.awaitText("Sharing lets them read, never write. Whoever holds this family's recovery phrase can still restore a backup containing it."); compose.capture("screen-journal-privacy-large") }
    @Test fun episodesLight() { render("episodes"); compose.awaitText("End now"); compose.onNodeWithText("Log episode", substring=false).assertIsDisplayed().assertIsEnabled(); compose.capture("screen-episodes-redesign") }
    @Test fun episodesDarkLarge() { render("episodes",true,true); compose.awaitText("End now"); compose.onNodeWithText("Log episode", substring=false).assertIsDisplayed().assertIsEnabled(); compose.capture("screen-episodes-redesign-large") }
    @Test fun treatmentsLight() { render("treatments"); compose.awaitText("Hide cycle schedule"); compose.onNodeWithText("Add treatment", substring=false).assertIsDisplayed().assertIsEnabled(); compose.capture("screen-treatments-redesign") }
    // "Add treatment" sits under the current card now, not in the header, so at 2.0× the
    // card's own height puts it below the first fold: it is scrolled to, not expected on arrival.
    @Test fun treatmentsDarkLarge() { render("treatments",true,true); compose.awaitText("Hide cycle schedule"); compose.capture("screen-treatments-redesign-large"); compose.onNodeWithText("Cycle 6").performScrollTo(); compose.capture("screen-treatments-schedule-large"); compose.onNodeWithText("Add treatment", substring=false).performScrollTo().assertIsDisplayed().assertIsEnabled() }
    @Test fun assessmentsLight() { render("assessments"); compose.awaitText("Energy · not yet"); compose.awaitText("3/27"); compose.awaitText("Mood · 7/10"); compose.awaitText("Stress · 3/10"); compose.capture("screen-assessments-redesign") }
    @Test fun flaggedAssessmentDarkKeepsDangerCopyAndBandStatus() { assessment(true); render("assessments", dark=true); compose.awaitText("Self-harm thoughts"); compose.onNodeWithText("116 123", substring=true).performScrollTo().assertIsDisplayed(); compose.onNodeWithText("Samaritans", substring=true).assertExists(); compose.onNodeWithText("Flagged result").assertExists(); compose.capture("screen-assessments-flagged-dark") }
    @Test fun assessmentsDarkLarge() { render("assessments",true,true); compose.awaitText("3/27"); compose.awaitText("Mood · 7/10"); compose.awaitText("Stress · 3/10"); compose.capture("screen-assessments-redesign-large") }
    @Test fun questionnaireLightShowsItemFlagBeforeCompletionAndCancelsWithoutWriting() {
        val options = listOf(QuestionnaireOptionOut("Not at all", 0), QuestionnaireOptionOut("Several days", 1),
            QuestionnaireOptionOut("More than half the days", 2), QuestionnaireOptionOut("Nearly every day", 3))
        val def = QuestionnaireDefOut("phq9", "Patient Health Questionnaire-9", "PHQ-9", "mental_health",
            "Synthetic test catalog", "Over the last 2 weeks, how often have you been bothered by any of the following?",
            disclaimer = "Screening aid, not a diagnosis.", citation = "PHQ-9", max_score = 27,
            questions = listOf(
                QuestionnaireQuestionOut("q9", "Thoughts that you would be better off dead, or of hurting yourself", options),
                QuestionnaireQuestionOut("remaining", "Another unanswered fixture question", options)),
            item_flags = listOf(QuestionnaireItemFlagOut("q9", 1, "severe", "Thoughts of self-harm reported",
                "Talk to someone today. You don't have to finish this questionnaire first.", true)),
            bands = listOf(QuestionnaireBandOut(0, 4, "Minimal symptoms", "none")))
        api.on("$base/questionnaire-catalog", gson.toJson(QuestionnaireCatalogOut(listOf(def),
            CrisisResourcesOut("GB", listOf(CrisisLineOut("Samaritans", "116 123", "24 hours")),
                "https://findahelpline.com", "Call emergency services if you are in immediate danger."))))
        // Capture resting controls, not RenderThread-native ripple frames. This local
        // fixture changes only transient indication; real click/selection/scroll semantics
        // and production theme colors remain in place. HC/2x fixtures keep default ripples.
        render("assessments", steadyState = true)
        compose.awaitText("3/27"); compose.awaitText("Mood · 7/10"); compose.awaitText("Stress · 3/10")
        compose.onNodeWithText("Take", substring = false).performScrollTo().performClick()
        compose.awaitText(def.instructions)
        compose.onNodeWithText("Save", substring = false).assertIsNotEnabled()
        compose.onAllNodesWithText("More than half the days", substring = false).onFirst().performScrollTo().performClick()
        compose.onAllNodesWithText("More than half the days", substring = false).onFirst().assertIsSelected()
        compose.onNode(hasText("Needs attention", substring = false) and hasAnyAncestor(isDialog())).assertIsDisplayed()
        val pinnedScore = compose.onNodeWithText("Score so far: 2 / 27").assertIsDisplayed()
            .getUnclippedBoundsInRoot()
        compose.captureDialog("assessment-form-light-selected")
        val warning = compose.onNodeWithText("Thoughts of self-harm reported", substring = true)
        val nextQuestion = compose.onNodeWithText("2. Another unanswered fixture question")
        Assert.assertTrue("The item warning must precede the next question",
            warning.getUnclippedBoundsInRoot().top < nextQuestion.getUnclippedBoundsInRoot().top)
        warning.performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("116 123", substring = true).performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Call emergency services if you are in immediate danger.").performScrollTo().assertIsDisplayed()
        warning.assertIsDisplayed()
        compose.onNodeWithText("Save", substring = false).assertIsNotEnabled()
        compose.onNode(hasText("Needs attention", substring = false) and hasAnyAncestor(isDialog())).assertIsDisplayed()
        val scoreAfterScroll = compose.onNodeWithText("Score so far: 2 / 27").assertIsDisplayed()
            .getUnclippedBoundsInRoot()
        Assert.assertEquals("Score remains fixed while questions scroll", pinnedScore.top, scoreAfterScroll.top)
        Assert.assertTrue("Live score precedes the fixed actions", scoreAfterScroll.bottom <=
            compose.onNodeWithText("Save", substring = false).getUnclippedBoundsInRoot().top)
        compose.captureDialog("assessment-form-light-flag-before-complete")
        compose.onNodeWithText("Cancel", substring = false).performClick()
        Assert.assertTrue(api.requests.none { it == "POST $base/assessments" })
        compose.onAllNodes(isDialog()).assertCountEquals(0)
    }
    @Test fun assessmentsHighContrastLabelsAndFormCancel() {
        render("assessments", contrast=true)
        compose.awaitText("Energy · not yet"); compose.awaitText("3/27"); compose.awaitText("Mood · 7/10"); compose.awaitText("Stress · 3/10")
        compose.capture("assessments-high-contrast")
        compose.onNodeWithText("Take", substring=false).performScrollTo().performClick()
        compose.awaitText("Choose one answer for each question.")
        compose.onNodeWithText("Score so far: 0 / 27").assertIsDisplayed()
        compose.onNodeWithText("Save", substring = false).assertIsNotEnabled().assertIsDisplayed()
        compose.captureDialog("assessment-form-high-contrast")
        compose.onNodeWithText("Cancel", substring=false).performClick()
        Assert.assertTrue(api.requests.none { it == "POST $base/assessments" })
        compose.onNodeWithText("3/27", substring=true).assertExists()
    }
    @Test fun assessmentsDarkLargeHighContrastLabelsAndFormCancel() {
        render("assessments", dark=true, large=true, contrast=true)
        compose.awaitText("Energy · not yet"); compose.awaitText("3/27"); compose.awaitText("Mood · 7/10"); compose.awaitText("Stress · 3/10")
        compose.capture("assessments-dark-large-high-contrast")
        compose.onNodeWithText("Minimal symptoms", substring=false).performScrollTo().assertIsDisplayed()
        compose.waitForIdle()
        compose.capture("assessments-dark-large-high-contrast-severity")
        compose.onNodeWithText("Take", substring=false).performScrollTo().performClick()
        compose.awaitText("Choose one answer for each question.")
        compose.onNodeWithText("Score so far: 0 / 27").assertIsDisplayed()
        compose.onNodeWithText("Save", substring = false).assertIsNotEnabled().assertIsDisplayed()
        compose.captureDialog("assessment-form-dark-large-high-contrast")
        compose.onNodeWithText("Cancel", substring=false).performClick()
        Assert.assertTrue(api.requests.none { it == "POST $base/assessments" })
    }
    @Test fun flaggedAssessmentRetainsCountryCrisisHelp() {
        assessment(true); render("assessments")
        compose.awaitText("Self-harm thoughts")
        compose.onNodeWithText("116 123",substring=true).performScrollTo()
        compose.capture("screen-assessments-flagged")
        compose.onNodeWithText("Samaritans",substring=true).assertExists()
        compose.onNodeWithText("Flagged result").assertExists()
    }
    @Test fun flaggedAssessmentDarkLargeRetainsAdviceAndContact() {
        assessment(true); render("assessments",true,true)
        compose.awaitText("Self-harm thoughts")
        // This is a separate read from the assessment. Capture the settled check-in, too.
        compose.awaitText("Mood · 7/10")
        compose.awaitText("Stress · 3/10")
        compose.onNodeWithText("116 123",substring=true).performScrollTo()
        compose.capture("screen-assessments-flagged-large")
        compose.onNodeWithText("Samaritans",substring=true).assertExists()
    }
    @Test fun privateOtherAdultIsNotFetchedEvenForOwner() {
        member("other-user"); render("journal")
        compose.awaitText("Maya Ellison's journal is private to them. Only they can choose to share it with the family.")
        Assert.assertFalse(api.requests.any { it.contains("journal-entries") || it.contains("/sleep") || it.contains("/records") })
    }
    @Test fun sharedOtherAdultCanReadButCannotWrite() {
        member("other-user","family"); render("journal")
        compose.awaitText("Shared with your family. Never in reports or shares.")
        compose.onNodeWithText("Save today's entry").assertDoesNotExist()
        compose.onNodeWithText("Who can see this").assertDoesNotExist()
        compose.awaitText("A quiet walk after breakfast helped today.")
        compose.onAllNodesWithContentDescription("Delete entry for ", substring = true).assertCountEquals(0)
    }
    @Test fun authorizationMustResolveBeforeAnyDiaryRead() {
        member(delay=2_000); render("journal")
        Assert.assertFalse(api.requests.any { it.contains("journal-entries") })
        compose.awaitText("A quiet walk after breakfast helped today.")
        Assert.assertTrue(api.requests.any { it.contains("journal-entries") })
    }
    @Test fun viewerNotificationCannotOpenQuestionnaire() {
        render("assessments",role="viewer",initialTakeKey="phq9")
        compose.awaitText("3/27")
        compose.onNodeWithText("Take questionnaire").assertDoesNotExist()
        compose.onNodeWithText("Thoughts of self-harm").assertDoesNotExist()
    }
    @Test fun endEpisodeFailureRemainsOngoing() {
        api.on("$base/episodes/ongoing","""{"detail":"End failed"}""",503)
        render("episodes"); compose.awaitText("End now"); compose.onNodeWithText("End now").performClick()
        compose.waitUntilShowing(5_000) { compose.onAllNodesWithText("End failed", substring=true).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText("End now").assertExists()
        Assert.assertEquals(1,api.requestBodies.count { it.first=="PATCH" && it.second.endsWith("/ongoing") })
    }
    @Test fun treatmentCompletionFailurePreservesPrivateBody() {
        api.on("$base/treatment-cycles",gson.toJson(listOf(cycle.copy(started_on="2026-01-01",cycles_planned=1))))
        api.on("$base/treatment-cycles/cycle","""{"detail":"Completion failed"}""",503)
        render("treatments"); compose.awaitText("Mark as completed"); compose.onNodeWithText("Mark as completed").performClick()
        compose.waitUntilShowing(5_000) { compose.onAllNodesWithText("Completion failed", substring=true).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText("Mark as completed").assertExists()
        val body=api.requestBodies.first { it.first=="PATCH" }.third
        Assert.assertTrue(body.contains("\"exclude_from_processing\":true"))
        Assert.assertTrue(body.contains("\"status\":\"completed\""))
    }
    @Test fun switchingPersonClearsPriorJournalBeforeNewResponse() {
        api.on("$base/members", """[{"id":"mem-1","display_name":"Maya Ellison","user_id":"user-1","journal_visibility":"private"},{"id":"mem-2","display_name":"Child","journal_visibility":"private"}]""")
        render("journal"); compose.awaitText("A quiet walk after breakfast helped today.")
        api.on("$base/journal-entries", "[]", bodyDelayMs=800)
        compose.runOnIdle { ActivePerson.memberId="mem-2" }
        compose.onNodeWithText("A quiet walk after breakfast helped today.").assertDoesNotExist()
        compose.awaitText("Caregivers only. Never in reports or shares.")
    }
    @Test fun visibilityChangeRefreshesAuthorPolicy() {
        api.on("$base/members/mem-1/journal-visibility", """{"member_id":"mem-1","journal_visibility":"family"}""")
        render("journal"); compose.awaitText("Who can see this")
        compose.onNodeWithText("Who can see this").performClick()
        compose.awaitText("Share with my family")
        member(visibility="family")
        compose.onNodeWithText("Share with my family").performClick()
        compose.awaitText(JournalShareCopy.body("Ellison household"))
        Assert.assertFalse(api.requests.any { it.contains("journal-visibility") })
        compose.onNodeWithText(JournalShareCopy.CONFIRM).performClick()
        compose.awaitText("Shared with your family. Never in reports or shares.")
        compose.onNodeWithText("Who can see this").performClick()
        compose.awaitText("Make it private again")
    }
    @Test fun moodCorrectionUpdatesExistingReadingInsteadOfCreatingDuplicate() {
        api.onMethod("$base/measurements/mood","PATCH",gson.toJson(MeasurementOut("mood","mem-1","other","","2026-09-06T08:00:00Z",8.0,custom_metric="mood")))
        render("assessments"); compose.awaitText("Mood · 7/10")
        compose.onNodeWithText("Rate Mood").performClick()
        compose.onNodeWithText("8",useUnmergedTree=true).performScrollTo().performClick()
        compose.waitUntilShowing(5_000) { api.requestBodies.any { it.first=="PATCH" && it.second.endsWith("/measurements/mood") } }
        Assert.assertFalse(api.requestBodies.any { it.first=="POST" && it.second.endsWith("/measurements") })
    }
    @Test fun initialMoodCreateWaitsForRowBeforeImmediateCorrection() {
        api.on("$base/measurements", "[]")
        render("assessments"); compose.awaitText("Mood · not yet")
        compose.onNodeWithText("Rate Mood").performClick()
        // Disabled semantics belong to the clickable chip, not its unmerged Text child.
        // Settle the initial empty read BEFORE replacing the GET response with a saved row.
        val seven = compose.onNode(hasText("7", substring = false) and hasClickAction())
        compose.waitUntilShowing(20_000) {
            runCatching { seven.assertIsEnabled(); true }.getOrDefault(false)
        }
        compose.onNodeWithText("Mood · not yet").assertExists()
        Assert.assertEquals(1, api.requests.count { it == "GET $base/measurements" })
        val saved=MeasurementOut("created-mood","mem-1","other","","2026-09-06T08:00:00Z",7.0,custom_metric="mood")
        api.onMethod("$base/measurements","POST",gson.toJson(saved))
        // Both write and its follow-up read are delayed. Once the second GET starts,
        // the former implementation cleared busy while still retaining the empty first GET.
        api.on("$base/measurements",gson.toJson(listOf(saved)),bodyDelayMs=1_000)
        api.onMethod("$base/measurements/created-mood","PATCH",gson.toJson(saved.copy(value=8.0)))
        seven.performScrollTo().assertIsDisplayed().assertIsEnabled().performClick()
        compose.waitUntilShowing(30_000) { api.requests.count { it=="GET $base/measurements" } >= 2 }
        compose.onNodeWithText("8").assertIsNotEnabled()
        Assert.assertEquals(1,api.requests.count { it=="POST $base/measurements" })
        compose.waitUntilShowing(30_000) {
            runCatching { compose.onNodeWithText("8").assertIsEnabled(); true }.getOrDefault(false)
        }
        compose.onNodeWithText("8",useUnmergedTree=true).performScrollTo().performClick()
        compose.waitUntilShowing(15_000) { api.requests.any { it=="PATCH $base/measurements/created-mood" } }
        Assert.assertEquals(1,api.requests.count { it=="POST $base/measurements" })
        Assert.assertTrue(api.requestBodies.first { it.first=="PATCH" && it.second.endsWith("created-mood") }.third.contains("8.0"))
    }
    @Test fun failedFactorHistoryDoesNotRenderCorrelations() {
        api.on("$base/measurements", "{}",503)
        render("episodes"); compose.awaitText("End now")
        compose.onNodeWithText("Patterns (experimental)",substring=true).performScrollTo().performClick()
        compose.awaitText("Patterns unavailable — complete recent history could not be loaded.")
        compose.onAllNodesWithText("association (r =",substring=true).assertCountEquals(0)
    }
    @Test fun treatmentReminderUsesServerArmEndpointOnly() {
        api.on("$base/treatment-cycles/cycle/reminders",gson.toJson(cycle.copy(reminders_event_id="event")))
        render("treatments"); compose.awaitText("Hide cycle schedule")
        compose.onNodeWithContentDescription("Add infusion reminders for Adalimumab").performScrollTo().performClick()
        compose.waitUntilShowing(5_000) { api.requests.any { it=="POST $base/treatment-cycles/cycle/reminders" } }
        compose.awaitText("Infusion-day reminders on")
        Assert.assertFalse(api.requestBodies.any { it.first=="POST" && it.second.endsWith("/events") })
    }
    // The two episode reads are deliberately on opposite sides of the read fallback, and the
    // split is the contract: the pattern READINGS must be the exact series (a vaulted display
    // sample would change the correlation without saying so, so they use rawApi and fail loudly),
    // while the episode HISTORY reads through OfflineFallbackApi so the list, the severity chart
    // and the record itself still open from the vault when the transport is down.
    @Test fun exactEpisodeFactorsBypassTheFallbackWhileHistoryReadsThroughIt() = kotlinx.coroutines.runBlocking {
        val repo=api.repository(); val raw=repo.rawApi
        var sampledMeasurementCalls=0; var historyCallsThroughTheWrapper=0
        val wrapped=java.lang.reflect.Proxy.newProxyInstance(ApiService::class.java.classLoader,arrayOf(ApiService::class.java)) { _,method,args ->
            if(method.name=="measurements") { sampledMeasurementCalls++; throw java.io.IOException("Sampled fallback") }
            if(method.name=="episodes") historyCallsThroughTheWrapper++
            method.invoke(raw,*(args?:emptyArray()))
        }
        DossierMDRepository::class.java.getDeclaredField("api").apply { isAccessible=true }.set(repo,wrapped)
        Assert.assertEquals(2,loadEpisodeFactors(repo,FAMILY_ID,"mem-1",day).size)
        Assert.assertEquals(3,loadEpisodeHistory(repo,FAMILY_ID,"mem-1").items.size)
        Assert.assertEquals("Pattern readings never come from the sampled fallback",0,sampledMeasurementCalls)
        Assert.assertEquals("Episode history reads through the vault-backed wrapper",1,historyCallsThroughTheWrapper)
    }
}
