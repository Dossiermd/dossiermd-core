package com.dossiermd.ui

import androidx.compose.foundation.verticalScroll
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import com.dossiermd.ui.theme.ThemeMode
import com.google.gson.Gson
import java.time.LocalDate
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

internal fun enableSpeechRecognition() {
    org.robolectric.shadows.ShadowSpeechRecognizer.setIsOnDeviceRecognitionAvailable(true)
    val app = org.robolectric.RuntimeEnvironment.getApplication()
    org.robolectric.Shadows.shadowOf(app).grantPermissions(android.Manifest.permission.RECORD_AUDIO)
    org.robolectric.Shadows.shadowOf(app.packageManager).addResolveInfoForIntent(
        android.content.Intent(android.speech.RecognitionService.SERVICE_INTERFACE),
        android.content.pm.ResolveInfo().apply {
            serviceInfo = android.content.pm.ServiceInfo().apply {
                packageName = "test.speech"
                name = "RecognitionService"
            }
        },
    )
}

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class CaptureRedesignTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val gson = Gson()
    @Before fun setup() {
        api = FakeApi(); ActivePerson.memberId = "mem-1"; VoiceCaptureLog.clear()
        // The confirm card's range block is the summary's delivered policy for the spoken row.
        api.onSummaryPolicies(FAMILY_ID) { _, metric -> if (metric == "blood_pressure") testGeneralBpRange() else null }
        api.on("$base/members", """[{"id":"mem-1","display_name":"Maya Wilson","is_self":true,"user_id":"user-1"},{"id":"mem-2","display_name":"Robert Wilson","is_self":false}]""")
    }
    // ActivePerson is process-wide and these classes share one JVM fork — see the note in
    // MeasurementsAdaptiveTest. A person left set here leaks into every later class.
    // VoiceCaptureLog is the same kind of process-wide singleton.
    @After fun close() { api.stop(); ActivePerson.memberId = null; VoiceCaptureLog.clear() }
    private fun voice(dark: Boolean = false, large: Boolean = false) {
        val repo = api.repository()
        compose.renderScreen(theme = if (dark) ThemeMode.DARK else ThemeMode.LIGHT, fontScale = if (large) 2f else 1f) {
            VoiceAssistant(repo, testSession(), {}, initialMemberId = "mem-2")
        }
        compose.awaitText("Recording for Robert")
    }
    @Test fun captureLight() { voice(); compose.captureDialog("capture-redesign") }
    @Test fun captureDark() { voice(true); compose.captureDialog("capture-redesign-dark") }
    @Test fun captureLarge() { voice(true,true); compose.captureDialog("capture-redesign-large") }
    @Test
    @Config(shadows = [CountingSpeechRecognizer::class])
    fun autoStartRunsTheGrantedMicPathOnceAcrossRecomposition() {
        enableSpeechRecognition()
        CountingSpeechRecognizer.starts = 0
        val repo = api.repository()
        compose.renderScreen { VoiceAssistant(repo, testSession(), {}, initialMemberId = "mem-2", autoStart = true) }
        compose.onNodeWithContentDescription("Finish speaking").assertExists()
        val recognizer = org.robolectric.shadows.ShadowSpeechRecognizer.getLatestSpeechRecognizer()
        val shadow = org.robolectric.Shadows.shadowOf(recognizer)
        Assert.assertEquals(1, CountingSpeechRecognizer.starts)
        // The strict on-device factory replaces the old best-effort offline hint.
        Assert.assertFalse(shadow.lastRecognizerIntent.getBooleanExtra(android.speech.RecognizerIntent.EXTRA_PREFER_OFFLINE, false))

        compose.runOnIdle { shadow.triggerOnRmsChanged(6f) }
        compose.waitForIdle()
        Assert.assertEquals(1, CountingSpeechRecognizer.starts)
        compose.runOnIdle { shadow.triggerOnError(android.speech.SpeechRecognizer.ERROR_NO_MATCH) }
        compose.onNodeWithContentDescription("Start speaking").assertExists()
        Assert.assertEquals(1, CountingSpeechRecognizer.starts)
        Assert.assertTrue(api.requestBodies.none { it.first == "POST" })
    }

    @Test fun voiceWithoutAutoStartLeavesTheMicIdle() {
        enableSpeechRecognition()
        voice()
        compose.onNodeWithContentDescription("Start speaking").assertExists()
        val recognizer = org.robolectric.shadows.ShadowSpeechRecognizer.getLatestSpeechRecognizer()
        Assert.assertNull(org.robolectric.Shadows.shadowOf(recognizer).lastRecognizerIntent)
    }

    @Test fun autoStartParsesForTheSelectedPersonAfterTheRosterLoads() {
        enableSpeechRecognition()
        proposal()
        val roster = kotlinx.coroutines.CompletableDeferred<List<MemberDto>>()
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun members(familyId: String): List<MemberDto> = roster.await()
        })
        compose.renderScreen { VoiceAssistant(repo, testSession(), {}, initialMemberId = "mem-2", autoStart = true) }
        compose.onNodeWithContentDescription("Finish speaking").assertExists()
        compose.runOnIdle {
            roster.complete(listOf(MemberDto("mem-1", "Maya Wilson", is_self = true), MemberDto("mem-2", "Robert Wilson")))
        }
        compose.awaitText("Listening for Robert")
        val recognizer = org.robolectric.shadows.ShadowSpeechRecognizer.getLatestSpeechRecognizer()
        compose.runOnIdle {
            org.robolectric.Shadows.shadowOf(recognizer).triggerOnResults(android.os.Bundle().apply {
                putStringArrayList(android.speech.SpeechRecognizer.RESULTS_RECOGNITION, arrayListOf("blood pressure 138 over 86"))
            })
        }
        compose.waitUntil(5_000) { api.requestBodies.any { it.second.endsWith("/voice-intent") } }
        val body = api.requestBodies.first { it.second.endsWith("/voice-intent") }.third
        Assert.assertEquals("mem-2", gson.fromJson(body, VoiceIntentRequest::class.java).member_id)
        Assert.assertTrue(api.requestBodies.none { it.second.endsWith("/apply-batch") })
    }

    @Test fun autoStartKeepsTheSelectedPersonWhileTheRosterIsPending() {
        enableSpeechRecognition()
        proposal()
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun members(familyId: String): List<MemberDto> = kotlinx.coroutines.awaitCancellation()
        })
        compose.renderScreen { VoiceAssistant(repo, testSession(), {}, initialMemberId = "mem-2", autoStart = true) }
        compose.onNodeWithContentDescription("Finish speaking").assertExists()
        val recognizer = org.robolectric.shadows.ShadowSpeechRecognizer.getLatestSpeechRecognizer()
        compose.runOnIdle {
            org.robolectric.Shadows.shadowOf(recognizer).triggerOnResults(android.os.Bundle().apply {
                putStringArrayList(android.speech.SpeechRecognizer.RESULTS_RECOGNITION, arrayListOf("blood pressure 138 over 86"))
            })
        }
        compose.waitUntil(5_000) { api.requestBodies.any { it.second.endsWith("/voice-intent") } }
        val body = api.requestBodies.first { it.second.endsWith("/voice-intent") }.third
        Assert.assertEquals("mem-2", gson.fromJson(body, VoiceIntentRequest::class.java).member_id)
    }

    @org.robolectric.annotation.Implements(className = "android.speech.SpeechRecognizerImpl", isInAndroidSdk = false)
    class CountingSpeechRecognizer : org.robolectric.shadows.ShadowSpeechRecognizerImpl() {
        companion object { var starts = 0 }

        @org.robolectric.annotation.Implementation
        override fun startListening(intent: android.content.Intent) {
            starts++
            super.startListening(intent)
        }
    }
    // Idle and listening are now the SAME capture surface — "Type instead" is the only
    // way to the typed fallback, and it stays hidden until asked for.
    @Test fun typedFallbackIsBehindTypeInstead() {
        voice()
        compose.onNodeWithText("Type what to log").assertDoesNotExist()
        compose.onNodeWithText("Parse").assertDoesNotExist()
        compose.onNodeWithText("Type instead").performClick()
        compose.onNodeWithText("Type what to log").assertIsDisplayed()
        compose.onNodeWithText("Use voice instead").assertIsDisplayed()
    }
    @Test fun activeListeningUsesTheReferenceHierarchy() {
               val people = listOf(
            MemberDto("mem-1", "Maya Wilson"),
            MemberDto("mem-2", "Robert Wilson"),
            MemberDto("mem-3", "Nadia Wilson"),
            MemberDto("mem-4", "Theo Wilson"),
        )
        compose.renderScreen(theme = ThemeMode.DARK) {
            CaptureListeningScreen(
                repo = api.repository(), familyId = FAMILY_ID, members = people,
                selectedMemberId = "mem-2", listening = true, audioLevel = .65f,
                onMicTap = {}, onCancel = {},
            )
        }

        compose.onNodeWithText("Recording for", substring = false).assertIsDisplayed()
        compose.onNodeWithText("Cancel", substring = false).assertIsDisplayed()
        compose.onNodeWithText("Listening for Robert", substring = false).assertIsDisplayed()
        compose.onNodeWithContentDescription("Finish speaking").assertIsDisplayed()
        compose.onNodeWithText("Tap to finish · audio stays on your device", substring = false).assertIsDisplayed()
        compose.onNodeWithText("Type instead", substring = false).assertIsDisplayed()
        compose.onNodeWithText("Type what to log").assertDoesNotExist()
        compose.onNodeWithText("Parse").assertDoesNotExist()
        compose.onNodeWithContentDescription("Maya Wilson").assertHasNoClickAction()
        compose.onNodeWithContentDescription("Robert Wilson, selected").assertHasNoClickAction()
        compose.capture("capture-listening-v3-reference")
    }
    // A roster read that fails must not disable the mic forever — self is always a local
    // member of this unit, and the failure is shown with a retry, never collapsed to empty.
    @Test fun rosterFailureFallsBackToSelfAndOffersRetry() {
        enableSpeechRecognition()
        api.on("$base/members", "{}", 503)
        val repo = api.repository()
        compose.renderScreen { VoiceAssistant(repo, testSession(), {}) }
        compose.awaitText("Recording for Robert")
        compose.onNodeWithText("Couldn't load who to record for.").assertIsDisplayed()
        compose.onNodeWithText("Try again").assertIsDisplayed()
        compose.onNodeWithContentDescription("Start speaking").assertIsEnabled()
    }
    // The same fallback must hold even when a DIFFERENT (non-self) person was already the
    // active/viewed one before the roster read failed — the fallback is always self, never
    // whichever id happened to be active, since only self is guaranteed valid without the roster.
    @Test fun rosterFailureFallsBackToSelfEvenWhenAnotherPersonWasActive() {
        ActivePerson.memberId = "mem-2" // Robert Wilson — not self, already active
        api.on("$base/members", "{}", 503)
        val repo = api.repository()
        compose.renderScreen { VoiceAssistant(repo, testSession(displayName = "Alice Smith"), {}) }
        compose.awaitText("Recording for Alice")
        compose.onNodeWithText("Recording for Robert", substring = false).assertDoesNotExist()
    }
    // Recent voice captures this session reassure that speaking is landing entries — a
    // best-effort, in-memory-only list that renders only once there is something to show.
    @Test fun capturedThisSessionListsRecentVoiceEntries() {
        val today = LocalDate.parse("2026-09-08")
        VoiceCaptureLog.record(FAMILY_ID, "mem-2", "Blood pressure — Robert", "${today}T08:00:00Z")
        // A capture for a DIFFERENT day, a different person, and a DIFFERENT FAMILY/unit must
        // never show here — the log is keyed by family+member so a unit switch cannot surface
        // another person's (or another family's) captures.
        VoiceCaptureLog.record(FAMILY_ID, "mem-2", "Weight — Robert", "2026-09-01T08:00:00Z")
        VoiceCaptureLog.record(FAMILY_ID, "mem-1", "Sleep — Maya", "${today}T08:00:00Z")
        VoiceCaptureLog.record("fam-other", "mem-2", "Dose — Robert", "${today}T09:00:00Z")
        val repo = api.repository()
        compose.renderScreen { VoiceAssistant(repo, testSession(), {}, initialMemberId = "mem-2", today = today) }
        compose.awaitText("Recording for Robert")
        // SectionLabel renders its title upper-cased VISUALLY only; semantics carry the original
        // string now (Common.kt SectionLabel a11y fix), so this must match natural case.
        compose.awaitText("Captured this session")
        compose.onNodeWithText("Blood pressure — Robert", substring = true).assertExists()
        compose.onNodeWithText("Weight — Robert", substring = true).assertDoesNotExist()
        compose.onNodeWithText("Sleep — Maya", substring = true).assertDoesNotExist()
        compose.onNodeWithText("Dose — Robert", substring = true).assertDoesNotExist()
    }
    // The reassurance is only ever built from a CONFIRMED write — recorded once the server
    // answers, never optimistically.
    @Test fun successfulApplyRecordsIntoCapturedThisSession() {
        proposal(); api.onMethod("$base/voice-intent/apply-batch", "POST", """{"results":[{"kind":"measurement","summary":"Saved","resource":"measurements","created_id":"new","created_ids":["new"]}]}""")
        voice(); parse()
        compose.onNodeWithTag("voice-confirm-save").performClick()
        compose.waitUntil(5_000) { VoiceCaptureLog.today(FAMILY_ID, "mem-2", java.time.LocalDate.now(displayZone())).isNotEmpty() }
    }
    private fun proposal(kind: String = "measurement") {
        api.onMethod("$base/voice-intent", "POST", gson.toJson(VoiceIntentOut(kind, .91, "blood pressure 138 over 86", "mem-2", "Robert Wilson", "Blood pressure", metric_type="blood_pressure", value=138.0, value2=86.0, unit="mmHg")))
    }
    private fun parse() {
        compose.onNodeWithText("Type instead").performClick()
        compose.onNodeWithText("Type what to log").performScrollTo().performTextInput("blood pressure 138 over 86")
        compose.onNodeWithText("Parse").performClick()
        compose.awaitText("91% sure")
        // 138/86 against the delivered 90–120/60–80: the strip names the component and its verdict.
        compose.awaitText("Systolic: 138 mmHg · ${CAPTURE_LABELS.getValue("high")}")
    }
    @Test fun confirmLightPreservesProposalUntilExplicitWrite() {
        proposal(); voice(); parse()
        Assert.assertFalse(api.requestBodies.any { it.second.endsWith("/apply-batch") })
        val parse = api.requestBodies.first { it.second.endsWith("/voice-intent") }
        Assert.assertTrue(parse.third.contains("mem-2"))
        compose.captureDialog("confirm-redesign")
    }
    @Test fun confirmDarkLargeAndInvalidPair() {
        proposal(); voice(true,true); parse()
        compose.onNodeWithText("Diastolic").performScrollTo().performTextClearance()
        compose.onNodeWithTag("voice-confirm-save").assertIsNotEnabled()
        compose.onNodeWithText("Diastolic").performTextInput("86")
        compose.onNodeWithTag("voice-confirm-save").assertIsEnabled()
        compose.captureDialog("confirm-redesign-large")
    }
    @Test fun confirmCorrectionPostsEditedMemberAndValues() {
        proposal(); api.onMethod("$base/voice-intent/apply-batch", "POST", """{"results":[{"kind":"measurement","summary":"Saved","resource":"measurements","created_id":"new","created_ids":["new"]}]}""")
        voice(); parse()
        compose.onNodeWithText("Systolic").performScrollTo().performTextReplacement("132")
        compose.onNodeWithTag("voice-confirm-save").performClick()
        compose.waitUntil(5000) { api.requestBodies.any { it.second.endsWith("/apply-batch") } }
        val body = api.requestBodies.first { it.second.endsWith("/apply-batch") }.third
        Assert.assertTrue(body.contains("132.0")); Assert.assertTrue(body.contains("mem-2"))
    }
    @Test fun manualLightRealPayload() {
        var saved: MeasurementCreate? = null
        compose.renderScreen { AddMeasurementDialog("mem-2", {}, { saved=it }, defaultMetric="blood_pressure", memberName="Robert Wilson", initialCapturedAt=java.time.Instant.parse("2026-09-08T08:12:00Z")) }
        compose.onNodeWithContentDescription("Systolic value").performScrollTo().performTextInput("138")
        compose.onNodeWithContentDescription("Diastolic value").performScrollTo().performTextInput("86")
        compose.onNodeWithText("Note", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("Optional note").performTextInput("After breakfast")
        compose.onNodeWithText("Done", substring = false).performClick()
        compose.awaitText("After breakfast")
        compose.onNodeWithText("Save reading").performClick()
        Assert.assertEquals("mem-2", saved?.member_id); Assert.assertEquals(86.0, saved?.value2)
        Assert.assertNotNull(saved?.measured_at)
        Assert.assertEquals("After breakfast", saved?.notes)
        api.onMethod("$base/measurements", "POST", gson.toJson(MeasurementOut("new", "mem-2", "blood_pressure", "mmHg", saved!!.measured_at!!, 138.0, 86.0)))
        kotlinx.coroutines.runBlocking { api.repository().logMeasurement(FAMILY_ID, saved!!) }
        val actual = api.requestBodies.first { it.first == "POST" && it.second.endsWith("/measurements") }
        Assert.assertEquals("After breakfast", gson.fromJson(actual.third, MeasurementCreate::class.java).notes)
    }
    @Test fun manualDarkLargeBlankSteppersInitializeAndAdjustTheValue() {
        compose.renderScreen(theme=ThemeMode.DARK,fontScale=2f) { AddMeasurementDialog("mem-1", {}, {}, lockedMetric="blood_pressure", initialCapturedAt=java.time.Instant.parse("2026-09-08T08:12:00Z")) }
        compose.onNodeWithText("Save reading").assertIsNotEnabled()
        compose.onNodeWithContentDescription("Increase Systolic").assertIsEnabled().performClick()
        compose.onNodeWithContentDescription("Systolic value").assertTextContains("1")
        compose.onNodeWithContentDescription("Decrease Systolic").performClick()
        compose.onNodeWithContentDescription("Systolic value").assertTextContains("0")
        // No capture here: the editor's own goldens live with the reading page's tests
        // (person-manual-reading-*), and this class's other goldens are unrelated surfaces.
    }
    @Test fun fullPageBlankSteppersInitializeAndAdjustTheValue() {
        compose.renderScreen {
            AddMeasurementDialog(
                "mem-1", {}, {}, lockedMetric = "blood_pressure",
                initialCapturedAt = java.time.Instant.parse("2026-09-08T08:12:00Z"),
            )
        }
        for (label in listOf("Systolic", "Diastolic")) {
            compose.onNodeWithContentDescription("$label value").assert(SemanticsMatcher.expectValue(
                androidx.compose.ui.semantics.SemanticsProperties.EditableText, androidx.compose.ui.text.AnnotatedString("")))
        }
        compose.onNodeWithContentDescription("Increase Systolic").assertIsEnabled().performClick()
        compose.onNodeWithContentDescription("Systolic value").assertTextContains("1")
        compose.onNodeWithContentDescription("Decrease Systolic").performClick()
        compose.onNodeWithContentDescription("Systolic value").assertTextContains("0")
    }
    @Test fun builtInMeasurementsRejectNegativeTypingAndCannotStepBelowZero() {
        compose.renderScreen {
            AddMeasurementDialog(
                "mem-1", {}, {}, lockedMetric = "weight",
                initialCapturedAt = java.time.Instant.parse("2026-09-08T08:12:00Z"),
            )
        }
        compose.onNodeWithContentDescription("Decrease Weight").assertIsNotEnabled()
        // measurementValueAllowed gates built-in typing on every client (web/iOS/Android).
        compose.onNodeWithContentDescription("Weight value").performTextInput("-5")
        compose.onNodeWithContentDescription("Weight value").assertTextContains("Tap to enter")
        compose.onNodeWithText("Save reading").assertIsNotEnabled()
        compose.onNodeWithContentDescription("Weight value").performTextInput("0")
        compose.onNodeWithContentDescription("Decrease Weight").assertIsNotEnabled()
        compose.onNodeWithContentDescription("Weight value").assertTextContains("0")
        // Hard bounds refuse before capture; zero is below 0.2 kg.
        compose.onNodeWithText("Enter Weight between 0.2 and 650 kg.").assertExists()
        compose.onNodeWithText("Save reading").assertIsNotEnabled()
        compose.onNodeWithContentDescription("Increase Weight").performClick()
        compose.onNodeWithContentDescription("Weight value").assertTextContains("1")
        compose.onNodeWithText("Save reading").assertIsEnabled()
    }

    @Test fun customMeasurementsStillAllowSignedValues() {
        compose.renderScreen {
            AddMeasurementDialog(
                "mem-1", {}, {}, lockedMetric = "other", defaultCustom = "Temperature delta",
                initialCapturedAt = java.time.Instant.parse("2026-09-08T08:12:00Z"),
            )
        }
        // The value field is labelled with the SERIES, so a locked custom reminder names itself.
        compose.onNodeWithContentDescription("Temperature delta value").performTextInput("-2")
        compose.onNodeWithContentDescription("Temperature delta value").assertTextContains("-2")
        compose.onNodeWithText("Save reading").assertIsEnabled()
    }

    @Test fun failedConfirmRetainsCorrectedFields() {
        proposal(); api.on("$base/voice-intent/apply-batch", "{}", 503)
        voice(); parse()
        compose.onNodeWithText("Systolic").performScrollTo().performTextReplacement("131")
        compose.onNodeWithTag("voice-confirm-save").performClick()
        // A 503 on the keyed apply says nothing about whether it landed, so the card says so.
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        // The corrected fields ARE the request already sent: they lock, and Retry (same key, same
        // bytes) is the way on - Confirm is not a second, different write.
        compose.onNodeWithTag("voice-confirm-save").assertIsNotEnabled()
        compose.onNodeWithText("131").assertExists()
        Assert.assertEquals(1, api.requests.count { it.endsWith("/apply-batch") })
        compose.retryUnknownWrite()
        compose.waitUntil(5_000) { api.requests.count { it.endsWith("/apply-batch") } == 2 }
        Assert.assertEquals(1, api.requestIdempotencyKeys.filter { it.first.endsWith("/apply-batch") }.map { it.second }.distinct().size)
    }
    /** The review dialog refuses every dismissal while applying (a second tap would log
     *  the reading twice), so an apply that never answers must end at the form-write deadline —
     *  with the corrected fields intact and the exits live again. */
    @Test fun aStalledConfirmReleasesAtTheWriteDeadline() {
        proposal()
        val applies = java.util.concurrent.atomic.AtomicInteger()
        var dismissed = 0
        val repo = api.repository()
        val raw = repo.rawApi
        // Never answers — and, unlike a MockWebServer body delay, is not rescued by the socket's
        // 10 s read timeout, which a DNS black hole or a trickling link never trips.
        repo.rebindApi(object : ApiService by raw {
            // The retained attempt dispatches its frozen bytes, so this is the overload that is called.
            override suspend fun voiceIntentApplyBatch(familyId: String, idempotencyKey: String, body: okhttp3.RequestBody): VoiceApplyBatchOut {
                applies.incrementAndGet()
                kotlinx.coroutines.awaitCancellation()
            }
        })
        compose.renderScreen { VoiceAssistant(repo, testSession(), { dismissed++ }, initialMemberId = "mem-2") }
        compose.awaitText("Recording for Robert")
        parse()
        compose.onNodeWithText("Systolic").performScrollTo().performTextReplacement("131")

        compose.mainClock.autoAdvance = false
        try {
            compose.onNodeWithTag("voice-confirm-save").performClick()
            compose.mainClock.advanceTimeByFrame()
            compose.onNodeWithTag("voice-confirm-save").assertIsNotEnabled()
            compose.onNodeWithContentDescription("Cancel").assertIsNotEnabled()
            compose.mainClock.advanceTimeBy(com.dossiermd.data.offline.OfflinePolicy.FORM_WRITE_DEADLINE_MS)
        } finally {
            compose.mainClock.autoAdvance = true
        }
        compose.waitForIdle()

        // The POST was abandoned, not refused: the server may have committed it, so the copy says the outcome is unknown rather than
        // "you're offline", which invites the retry that applies it twice. The apply is a keyed write
        // (voice-batch), so it is the keyed copy: a retry resends the same key.
        compose.onNodeWithText(OFFLINE_WRITE_MESSAGE).assertDoesNotExist()
        compose.onNodeWithText(KEYED_WRITE_UNKNOWN).assertExists()
        // Locked on the frozen request, with Retry offered; the exits are live again.
        compose.onNodeWithTag("voice-confirm-save").assertIsNotEnabled()
        compose.onNode(hasText("Retry") and hasClickAction()).assertIsEnabled()
        compose.onNodeWithContentDescription("Cancel").assertIsEnabled()
        compose.onNodeWithText("131").assertExists()
        Assert.assertEquals(1, applies.get())
        Assert.assertEquals(0, dismissed)
    }
    @Test fun viewerCannotOpenVoiceOrReadRegimen() {
        val repo = api.repository()
        compose.renderScreen { VoiceAssistant(repo, testSession(role="viewer"), {}) }
        compose.onNodeWithText("Parse").assertDoesNotExist()
        Assert.assertTrue(api.requests.isEmpty())
    }
    @Test fun unavailableReferenceNeverDisablesManualSave() {
        // The band is the summary's delivered policy, so that is the read that fails.
        api.on("$base/metric-ranges", "{}", 503)
        api.onSummaryUnavailable(FAMILY_ID)
        val repo = api.repository()
        compose.renderScreen { AddMeasurementDialog("mem-1", {}, {}, lockedMetric="blood_pressure", repo=repo, familyId=FAMILY_ID) }
        compose.onNodeWithContentDescription("Systolic value").performScrollTo().performTextInput("120")
        compose.onNodeWithContentDescription("Diastolic value").performScrollTo().performTextInput("80")
        compose.awaitText(CAPTURE_UNAVAILABLE)
        compose.onNodeWithText("Save reading").assertIsEnabled()
    }
    @Test fun onboardingFailedProfileDoesNotAdvance() {
        api.on("$base/members/mem-1", "{}", 503)
        val repo = api.repository(); val vm = testViewModel(repo)
        val session = testSession(onboarding=emptyMap()).let { it.copy(me=it.me.copy(disclaimer_acknowledged_at="2026-09-08T08:00:00Z")) }
        val member = MemberDto("mem-1", "Maya Wilson", is_self=true)
        compose.renderScreen { GettingStartedCard(vm, session, true, listOf(member), emptyList(), emptyList(), emptyList()) }
        compose.onNodeWithText("Birth year").performTextInput("1985")
        compose.onNodeWithText("Save").performScrollTo().performClick()
        compose.awaitText("Couldn't save. Your fields are unchanged.")
        compose.onNodeWithText("Complete your profile").assertExists()
        compose.onNodeWithText("1985").assertExists()
        compose.capture("onboarding-profile-failure")
    }
    @Test fun recoveryAllActualWordsLight() {
        compose.renderScreen { RecoveryPhraseCard((1..24).joinToString(" ") { "word$it" }) }
        compose.onNodeWithText("word24").assertExists()
        compose.capture("recovery-words-redesign")
    }
    @Test fun recoveryLargeWordCount() {
        compose.renderScreen(theme=ThemeMode.DARK,fontScale=2f) { androidx.compose.foundation.layout.Column(androidx.compose.ui.Modifier.verticalScrollCompat()) { RecoveryPhraseCard((1..24).joinToString(" ") { "word$it" }) } }
        compose.onNodeWithText("word24").performScrollTo().assertIsDisplayed()
        compose.capture("recovery-words-redesign-large")
    }
}

@androidx.compose.runtime.Composable
private fun androidx.compose.ui.Modifier.verticalScrollCompat(): androidx.compose.ui.Modifier = this.then(androidx.compose.ui.Modifier.verticalScroll(androidx.compose.foundation.rememberScrollState()))
