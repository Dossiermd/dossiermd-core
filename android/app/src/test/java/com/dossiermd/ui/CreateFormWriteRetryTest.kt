package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.runtime.Composable
import androidx.compose.material.icons.outlined.Close
import com.dossiermd.data.*
import com.dossiermd.ui.onboarding.relativesFailureMessage
import com.google.gson.JsonParser
import org.robolectric.RuntimeEnvironment
import java.time.LocalDate
import com.google.gson.Gson
import kotlinx.coroutines.launch
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.SocketPolicy
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.atomic.AtomicBoolean

/** TWIN: web CreateFormWriteRetry / iOS CreateFormWriteRetryTests. Actual editor and wire. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class CreateFormWriteRetryTest {
    @get:Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val clinicalRefusal = java.util.concurrent.atomic.AtomicInteger(0)
    private var clinicalExtraReads: () -> Unit = {}
    private var completed = 0
    private var restoration: androidx.compose.ui.test.junit4.StateRestorationTester? = null
    private var restoreActivity: android.app.Activity? = null
    @Volatile private var heldCreateResponse: java.util.concurrent.CountDownLatch? = null
    private lateinit var repo: DossierMDRepository
    private lateinit var vm: MainViewModel
    // Medical history's first-run setup is keyed "records", not "medical_history".
    private val session = testSession(onboarding = mapOf("welcome" to "done", "people" to "done", "nutrition" to "done", "records" to "done"))
    private val day = LocalDate.of(2026, 10, 16)
    private val gson = Gson()
    private val moment = "2026-10-16T12:00:00Z"
    private val originalTimezone = java.util.TimeZone.getDefault()
    private var clock = 1792152000000L
    private val event = """{"id":"saved-1","member_id":"mem-1","event_type":"other","scheduled_for":"2026-10-16","status":"scheduled","title":"Fictional reminder"}"""
    private val queueAck = """{"id":"saved-1","idempotent_replay":true}"""
    private val labPanelReply = """{"id":"saved-1","member_id":"mem-1","panel_type":"custom","panel_name":"Lab results","collected_on":"2026-10-16","source":"manual","fasting":false,"exclude_from_processing":false,"results":[{"id":"result-1","analyte":"Fictional marker","value":6.8,"unit":"","flag":"normal"}]}"""
    private val assessmentReply = """{"id":"saved-1","member_id":"mem-1","questionnaire_key":"phq9","taken_on":"2026-10-16","score":3,"max_score":3,"interpretation":"Example band","severity":"none","band_severity":"none","flags":[],"answers":{"q9":3},"created_at":"2026-10-16T12:00:00Z"}"""

    data class SentWrite(val key: String, val path: String, val body: String)
    data class CreateRetryCase(
        val id: String, val group: String, val mount: () -> Unit, val fill: () -> Unit,
        val submit: () -> Unit, val retry: () -> Unit, val wire: () -> List<SentWrite>,
        val savedCount: () -> Int, val lossAfterCommit: () -> Unit,
        val assertFieldsLocked: () -> Unit, val changeLiveContext: () -> Unit,
        val submitRaw: () -> Unit = {},
    )
    @Before fun setup() {
        java.util.TimeZone.setDefault(java.util.TimeZone.getTimeZone("UTC"))
        DateFormatPrefs.apply(AccountFormatPreferences(country = "GB", timezone = "UTC"))
        api = FakeApi().strict(); ActivePerson.memberId = "mem-1"; PendingAdd.target = null
        OfflineState.markOnline()
        val gson = Gson()
        val member = MemberDto("mem-1", "Fictional person", is_self = true, user_id = "user-1")
        api.on("$base/members", gson.toJson(listOf(member)))
        api.on("$base/members/mem-1", gson.toJson(member))
        api.on("$base/measurements", "[]"); api.on("$base/records", "[]")
        api.on("$base/metric-ranges", "[]"); api.on("$base/usage", "{}")
        api.on("$base/condition-catalog", "{\"concepts\":[]}")
        // Reads the master sync added to the nutrition/person screens and the measurement forms.
        api.on("$base/supplement-intakes", "[]")
        api.on("$base/measurements/summary", "[]")
        repo = api.repository(client = okhttp3.OkHttpClient.Builder().retryOnConnectionFailure(false).build())
    }
    @After fun cleanup() {
        WelcomeWizard.forceOpen = false
        PendingTrackStore.key = { javax.crypto.spec.SecretKeySpec(ByteArray(32) { 7 }, "AES") }
        compose.runSessionIo { WorkoutDraftStore.clear(RuntimeEnvironment.getApplication()); PendingTrackStore.clear(RuntimeEnvironment.getApplication()) }
        com.dossiermd.notify.RouteRecorder.discard()
        com.dossiermd.security.VaultCustody.lockInMemory()
        files.forEach { it.deleteRecursively() }
        api.stop(); ActivePerson.memberId = null; PendingAdd.target = null; OfflineState.markOnline()
        DateFormatPrefs.clear(); java.util.TimeZone.setDefault(originalTimezone)
    }
    private fun measurementCase(): CreateRetryCase {
        val rows = ConcurrentHashMap<String, String>()
        val sent = CopyOnWriteArrayList<SentWrite>()
        val lose = AtomicBoolean(false)
        return CreateRetryCase(
            id = "android:android/app/src/main/java/com/dossiermd/ui/AddMeasurementDialog.kt:AddMeasurementDialog:logMeasurement:1",
            group = "tracking",
            mount = {
                api.onMethodResponse("$base/measurements", "POST") { request ->
                    val key = request.getHeader("Idempotency-Key") ?: ""
                    sent.add(SentWrite(key, requireNotNull(request.path), request.body.readUtf8()))
                    rows.putIfAbsent(key.ifEmpty { "unkeyed-${sent.size}" }, "saved-1")
                    if (lose.getAndSet(false)) MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST)
                    else MockResponse().setResponseCode(201).setHeader("Content-Type", "application/json")
                        .setBody("""{"id":"saved-1","idempotent_replay":true}""")
                }
                // The mounted form reads the versioned registry; a strict fixture needs it.
                api.on("measurement-reference", gson.toJson(MeasurementReferenceOut(1, MEASUREMENT_REGISTRY_V1,
                    UrgentMedicalResourcesOut(1, "GB", "call 999 or 112", "call your local emergency number"))))
                val repo = api.repository(client = okhttp3.OkHttpClient.Builder().retryOnConnectionFailure(false).build())
                compose.renderScreen { PersonReadingScreen(repo, testSession(), "mem-1", { completed++ }, initialMetric = "weight") }
                compose.waitUntilShowing(20_000) { compose.onAllNodesWithContentDescription("Weight value").fetchSemanticsNodes().isNotEmpty() }
            },
            fill = {
                compose.onNodeWithContentDescription("Weight value").performScrollTo().performTextInput("72.5")
                compose.onNodeWithText("Note", substring = false).performScrollTo().performClick()
                compose.onNodeWithText("Optional note").performTextInput("Fictional café 🌱")
                compose.onNodeWithText("Done", substring = false).performClick()
            },
            submit = { compose.onNodeWithText("Save reading").performClick(); compose.awaitText(KEYED_WRITE_UNKNOWN) },
            retry = { compose.onNodeWithText("Retry", substring = false).performClick(); compose.waitUntilShowing(5_000) { completed == 1 } },
            wire = { sent.toList() }, savedCount = { rows.size }, lossAfterCommit = { lose.set(true) },
            assertFieldsLocked = {
                compose.onNodeWithContentDescription("Weight value").assertIsNotEnabled()
                compose.onNodeWithText("72.5").assertExists()
                compose.onNodeWithText("Fictional café 🌱").assertExists()
            },
            changeLiveContext = { compose.runOnIdle { clock += 600_000; ActivePerson.memberId = "mem-2"; java.util.TimeZone.setDefault(java.util.TimeZone.getTimeZone("Asia/Kathmandu")) } },
        )
    }
    /** One day-sheet row is the same ordinary keyed measurement create as the single
     *  form, through the real route-hosted editor in day mode. */
    private fun measurementDaySheetCase(): CreateRetryCase {
        val rows = ConcurrentHashMap<String, String>()
        val sent = CopyOnWriteArrayList<SentWrite>()
        val lose = AtomicBoolean(false)
        return CreateRetryCase(
            id = source("MeasurementDaySheet", "MeasurementDaySheet", "logMeasurement"),
            group = "tracking",
            mount = {
                api.onMethodResponse("$base/measurements", "POST") { request ->
                    val key = request.getHeader("Idempotency-Key") ?: ""
                    sent.add(SentWrite(key, requireNotNull(request.path), request.body.readUtf8()))
                    rows.putIfAbsent(key.ifEmpty { "unkeyed-${sent.size}" }, "saved-1")
                    if (lose.getAndSet(false)) MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST)
                    else MockResponse().setResponseCode(201).setHeader("Content-Type", "application/json")
                        .setBody("""{"id":"saved-1","idempotent_replay":true}""")
                }
                api.on("measurement-reference", gson.toJson(MeasurementReferenceOut(1, MEASUREMENT_REGISTRY_V1,
                    UrgentMedicalResourcesOut(1, "GB", "call 999 or 112", "call your local emergency number"))))
                val repo = api.repository(client = okhttp3.OkHttpClient.Builder().retryOnConnectionFailure(false).build())
                compose.renderScreen {
                    PersonReadingScreen(repo, testSession(), "mem-1", { completed++ }, initialMetric = "heart_rate",
                        initialCapturedAt = java.time.Instant.parse(moment), initialMode = MeasurementEntryMode.DAY)
                }
                awaitNode(hasText("Save readings", substring = false) and hasClickAction())
            },
            fill = {
                compose.onAllNodesWithContentDescription("Time picker")[0].performScrollTo().performClick()
                compose.onNodeWithText("OK", substring = false).performClick()
                text("Heart rate", "70")
                text("Notes (optional)", "Fictional café 🌱")
            },
            submit = { tap("Save readings"); compose.awaitText(KEYED_WRITE_UNKNOWN) },
            retry = {
                compose.onNodeWithText("Retry", substring = false).performScrollTo().performClick()
                waitOrShow("the row saved") { present("Saved") }
            },
            wire = { sent.toList() }, savedCount = { rows.size }, lossAfterCommit = { lose.set(true) },
            assertFieldsLocked = {
                locked("Heart rate", "70")
                locked("Notes (optional)", "Fictional café 🌱")
            },
            changeLiveContext = { compose.runOnIdle { clock += 600_000; ActivePerson.memberId = "mem-2"; java.util.TimeZone.setDefault(java.util.TimeZone.getTimeZone("Asia/Kathmandu")) } },
        )
    }
    private data class Acknowledgement(val baseline: () -> Int, val accepted: (Int) -> Boolean)
    private fun uiAcknowledgement(accepted: () -> Boolean) = Acknowledgement({ 0 }, { accepted() })
    private fun absent(label: String) = compose.onAllNodesWithText(label, substring = false).fetchSemanticsNodes().isEmpty()
    private fun present(label: String) = !absent(label)
    private fun dismissed(label: String) = uiAcknowledgement { absent(label) }
    private fun shown(label: String) = uiAcknowledgement { present(label) }
    private fun savedCallback() = uiAcknowledgement { completed == 1 }
    private fun closedDialog() = Acknowledgement(
        { compose.onAllNodes(isDialog()).fetchSemanticsNodes().size },
        { before -> compose.onAllNodes(isDialog()).fetchSemanticsNodes().size < before },
    )
    /** A refresh whose production trigger is onSuccess is an owner acknowledgement, unlike
     * observing the server request or the error disappearing as SUBMITTING begins. */
    private fun refreshed(endpoint: String) = Acknowledgement(
        { api.requests.count { it == "GET $base/$endpoint" } },
        { before -> api.requests.count { it == "GET $base/$endpoint" } > before },
    )
    /** Work on viewModelScope (the dose state, CreateFormMemory attempts) resumes on Robolectric's
     *  paused main looper, which compose's waitUntil does not run; a poll that waits on it must. */
    private fun pumpMainLooper() = org.robolectric.Shadows.shadowOf(android.os.Looper.getMainLooper()).idle()
    private fun settledDose() : Acknowledgement {
        val read = refreshed("supplement-intakes")
        return Acknowledgement(read.baseline) { before ->
            read.accepted(before) && compose.onAllNodesWithText("couldn't be saved", substring = true).fetchSemanticsNodes().isEmpty()
        }
    }
    private var routineCompleted = 0
    private var clinicalGolden = false
    private fun acknowledgement(id: String): Acknowledgement {
        if (id == "android/genetics-create") return dismissed("Gene")
        val (_, path, declaration, call, occurrence) = id.split(':')
        val file = path.substringAfterLast('/').removeSuffix(".kt")
        return when (file) {
            "CareTeamScreen" -> dismissed("Name")
            "GeneticsScreen" -> dismissed("Gene")
            "TreatmentScreen" -> dismissed("Regimen")
            "InsuranceScreen" -> when (call) {
                "createInsurancePolicy" -> dismissed("Insurer")
                "createInsuranceClaim" -> dismissed("Provider (who billed)")
                "createMedicalExpense" -> dismissed("Amount")
                else -> uiAcknowledgement { org.robolectric.shadows.ShadowToast.getTextOfLatestToast() == "Yearly renewal reminder added to the calendar" }
            }
            "PersistedLabPanelDialog" -> dismissed("Analyte name")
            "PersistedAssessmentDialog" -> dismissed("Selected answer")
            // The pending cadence reads "Retry every 3 months", so the prompt's other choice marks it open.
            "AssessmentsScreen" -> if (call == "logMeasurement") refreshed("measurements") else dismissed("Every month")
            "HubsScreen" -> savedCallback()
            "ReportsScreen" -> dismissed(if (call == "createReportTemplate") "Template name" else "Recipient email")
            "ImmunizationsScreen" -> refreshed("immunizations")
            "TravelScreen" -> shown(if (call == "addSupplement") "Added" else "Recorded")
            "EpisodesScreen" -> dismissed("Notes (optional)")
            "JournalScreen" -> refreshed("journal-entries")
            "SleepScreen" -> if (call == "logSleep") dismissed("Hours") else refreshed("events")
            "NewbornScreen" -> refreshed("newborn-logs")
            "CycleScreen" -> if (call == "logCycleDay") dismissed("Notes") else refreshed("events")
            "Screens" -> shown("Done")
            "HubPanels" -> when (call) {
                "logStandTest" -> dismissed("Resting (lying) heart rate")
                "logCheckin" -> dismissed("Save check-in")
                "logEpisode" -> refreshed("members/mem-1/trigger-analysis")
                else -> if (declaration == "HubScreeningBody") closedDialog() else {
                    val read = refreshed("events")
                    Acknowledgement(read.baseline) { before -> read.accepted(before) && absent("Couldn't update the reminder.") }
                }
            }
            "PregnancyScreen" -> if (declaration == "ReviewPregnancySession") dismissed("Save session")
                else refreshed(if (call == "createPregnancy") "pregnancies" else "pregnancy-logs")
            "NutritionScreen" -> when (call) {
                "logMeasurement" -> shown("Water saved.")
                "logMealPreset" -> refreshed("food-entries")
                "createMealPreset" -> dismissed("Name")
                else -> refreshed("food-entries")
            }
            "AllergiesScreen", "MedicalHistoryScreen" -> dismissed("Title")
            "PersonScreen" -> when (call) {
                "createRecord" -> dismissed("Title")
                "inviteMember" -> dismissed("Their email")
                "logDose" -> dismissed("Name (e.g. Insulin rapid)")
                else -> closedDialog()
            }
            "UsersScreen" -> dismissed("Email")
            "TreeScreen" -> dismissed("Full name")
            // A saved relative moves the capture to its condition stage; a saved condition closes it.
            "FamilyHistoryCapture" -> if (call == "createMember") dismissed("Full name") else dismissed("Title")
            // The follow-up steps mount directly (FollowUpHost): a medication/lab save calls onDone; a relative
            // shows "Added …"; an invite shows its result with a Done button.
            "MedicationStep", "LabStep" -> savedCallback()
            "RelativesStep" -> shown("Added Fictional relative.")
            "InviteStep" -> shown("Done")
            "OnboardingScreens" -> dismissed(when (declaration) {
                "OnboardMemberForm" -> "Their name"
                "OnboardRecordForm" -> "What is it? (e.g. Asthma)"
                "OnboardMeasurementForm" -> "Value (kg)"
                else -> "File selected"
            })
            "IntakeWizard" -> savedCallback()
            "CalendarScreen" -> if (call == "createEvent" && occurrence == "2") dismissed("Title") else dismissed("Edit")
            "ScreeningScreen" -> closedDialog()
            "ExerciseScreen" -> when {
                declaration == "saveTrack" || declaration == "GpsRecorderCard" -> refreshed("workout-sessions")
                call == "resolveEvent" -> refreshed("events")
                call == "copyRoutine" -> refreshed("workout-routines")
                call == "createWorkoutPlan" -> dismissed("Plan name (e.g. PPL)")
                call == "createRoutine" || call == "replaceRoutine" -> uiAcknowledgement { routineCompleted == 1 }
                call == "createExercise" -> closedDialog()
                else -> savedCallback()
            }
            "ClassBookingDialog" -> dismissed("Title")
            "NotificationsScreen" -> closedDialog()
            // Medication supply: the refill/count dialog closes once the item answers.
            "SupplyPanel" -> closedDialog()
            "SupplementsScreen" -> when {
                declaration == "AddSupplementDialog" -> savedCallback()
                declaration == "MedChangeCard" -> dismissed("Medication")
                occurrence == "1" -> dismissed("Log earlier dose")
                else -> settledDose()
            }
            "MainViewModel" -> when (call) {
                "logSupplementIntake" -> settledDose()
                else -> shown("Imported 1 day(s) from Health Connect.")
            }
            "Documents" -> dismissed(if (call == "uploadDocument") "Add a document" else "Upload a scan or folder")
            "FoodEstimate" -> savedCallback()
            "RouteImportState" -> refreshed("workout-sessions")
            "ParseDocumentScreen" -> shown("Saved 1 reading.")
            "MeasurementsScreen" -> uiAcknowledgement {
                // A locked field drops its SetText action, so match the field by label and value only.
                compose.onAllNodes(hasText("Note (e.g. started insulin)") and hasText("Fictional café note")).fetchSemanticsNodes().isEmpty()
            }
            "VoiceAssistant" -> shown("Done")
            else -> error("No actual host acknowledgement defined for $id")
        }
    }

    private fun source(file: String, declaration: String, call: String, occurrence: Int = 1) =
        if (file == "GeneticsScreen" && call == "createGeneticVariant") "android/genetics-create" else
        "android:android/app/src/main/java/com/dossiermd/ui/$file.kt:$declaration:$call:$occurrence"

    /** Every entry supplies a real host, controls and endpoint-specific replay response. The
     * first committed request disconnects without sending a body; response is delivered on retry.
     * Queued writes pass queueAck, forms/uploads pass full DTOs, batches pass their own markers. */
    private fun formCase(
        id: String, group: String, endpoint: String, response: String,
        fixture: () -> Unit, host: @Composable () -> Unit, fill: () -> Unit,
        save: () -> Unit, locked: () -> Unit, method: String = "POST", status: Int = 201,
        precommitLosses: Int = 0, precommitFailureStatus: Int? = null, afterReplay: () -> Unit = {},
    ): CreateRetryCase {
        val acknowledgement = acknowledgement(id)
        val committed = ConcurrentHashMap<String, SentWrite>()
        val sent = CopyOnWriteArrayList<SentWrite>()
        val lose = AtomicBoolean(false)
        val preflight = java.util.concurrent.atomic.AtomicInteger(precommitLosses)
        val refuse = AtomicBoolean(precommitFailureStatus != null)
        return CreateRetryCase(id, group,
            mount = {
                fixture()
                clinicalExtraReads()
                api.onMethodResponse(if (endpoint.startsWith("units/") || endpoint.startsWith("connections/")) endpoint else "$base/$endpoint", method) { request ->
                    if (preflight.getAndUpdate { remaining -> (remaining - 1).coerceAtLeast(0) } > 0) {
                        return@onMethodResponse MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST)
                    }
                    if (refuse.getAndSet(false)) {
                        return@onMethodResponse MockResponse().setResponseCode(requireNotNull(precommitFailureStatus)).setHeader("Content-Type", "application/json").setBody("""{"detail":"Review this fictional session"}""")
                    }
                    val wire = SentWrite(request.getHeader("Idempotency-Key").orEmpty(),
                        requireNotNull(request.path), capturedBody(request))
                    sent.add(wire)
                    val refusal = clinicalRefusal.getAndSet(0)
                    if (refusal != 0) return@onMethodResponse MockResponse().setResponseCode(refusal)
                        .setHeader("Content-Type", "application/json").setBody("""{"detail":"Check the fictional details"}""")
                    committed.putIfAbsent(wire.key.ifEmpty { "unkeyed-${sent.size}" }, wire)
                    heldCreateResponse?.let { check(it.await(20, java.util.concurrent.TimeUnit.SECONDS)) }
                    if (lose.getAndSet(false)) MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST)
                    else MockResponse().setResponseCode(status).setHeader("Content-Type", "application/json").setBody(response)
                }
                val restore = restoration
                if (restore == null) compose.renderScreen(heightDp = 1000,
                    theme = if (clinicalGolden) com.dossiermd.ui.theme.ThemeMode.DARK else com.dossiermd.ui.theme.ThemeMode.LIGHT,
                    fontScale = if (clinicalGolden) 1.5f else 1f, content = host)
                else {
                    RuntimeEnvironment.setQualifiers("+w412dp-h1000dp")
                    restore.setContent {
                        val context = androidx.compose.ui.platform.LocalContext.current
                        restoreActivity = generateSequence(context) { (it as? android.content.ContextWrapper)?.baseContext }
                            .filterIsInstance<android.app.Activity>().firstOrNull()
                        com.dossiermd.ui.theme.DossierMDTheme { host() }
                    }
                }
            }, fill = fill,
            submit = {
                save()
                compose.waitUntilShowing(20_000) { pumpMainLooper(); sent.isNotEmpty() }
                api.assertNoUnmatchedRequests()
                compose.awaitText(KEYED_WRITE_UNKNOWN)
            },
            retry = {
                val before = acknowledgement.baseline()
                Assert.assertFalse("$id already satisfied its success condition before Retry", acknowledgement.accepted(before))
                tap("Retry")
                waitOrShow("the same request sent again") { pumpMainLooper(); sent.size == 2 }
                waitOrShow("the success condition after Retry (baseline $before)") { pumpMainLooper(); acknowledgement.accepted(before) }
                compose.onAllNodesWithText(KEYED_WRITE_UNKNOWN, substring = true).assertCountEquals(0)
                afterReplay()
            }, wire = { sent.toList() }, savedCount = { committed.size }, lossAfterCommit = { lose.set(true) },
            assertFieldsLocked = locked, submitRaw = save,
            changeLiveContext = { compose.runOnIdle {
                clock += 600_000
                // These screens derive their owner from ActivePerson. Change civil-time defaults
                // under that owner and keep the subject: a person switch HIDES an unresolved
                // attempt until that person returns (pinned by
                // CreateFormMemoryTest), so switching here would hide the Retry under test.
                java.util.TimeZone.setDefault(java.util.TimeZone.getTimeZone("Asia/Kathmandu"))
            } },
        )
    }

    /** Preserve every byte and multipart field; only OkHttp's generated framing boundary changes. */
    private fun capturedBody(request: okhttp3.mockwebserver.RecordedRequest): String {
        val contentType = request.getHeader("Content-Type").orEmpty()
        if (!contentType.startsWith("multipart/")) return request.body.readUtf8()
        val boundary = contentType.substringAfter("boundary=", "").substringBefore(';').trim().trim('"')
        require(boundary.isNotEmpty()) { "Multipart boundary absent" }
        val encoded = request.body.readByteArray().toString(Charsets.ISO_8859_1)
        require(encoded.startsWith("--$boundary\r\n") && encoded.endsWith("--$boundary--\r\n"))
        return "--<boundary>" + encoded.removePrefix("--$boundary").replace("\r\n--$boundary", "\r\n--<boundary>")
    }

    /** A composed action must not recreate an already acknowledged adjacent write on Retry. */
    private fun assertWriteCount(endpoint: String, expected: Int, method: String = "POST") {
        val request = "$method $base/$endpoint"
        compose.waitUntilShowing(20_000) { api.requests.count { it == request } >= expected }
        compose.waitForIdle()
        Assert.assertEquals(request, expected, api.requests.count { it == request })
    }

    private fun tap(label: String, index: Int = -1) {
        // A text button, or an icon control that carries the same label as its description.
        val matcher = hasClickAction() and (hasText(label, substring = false) or hasContentDescription(label))
        awaitNode(matcher)
        clickChosen(matcher, index)
    }
    /** Waits for [matcher], pumping Robolectric's paused main looper only while it is absent (work
     *  such as viewModelScope dose state resumes there): a control already on screen is tapped
     *  without first flushing pending reads, which could re-seed a draft just typed. */
    private fun awaitNode(matcher: SemanticsMatcher) =
        waitOrShow("a node matching ${matcher.description}") { compose.onAllNodes(matcher).fetchSemanticsNodes().isNotEmpty() || run { pumpMainLooper(); false } }
    /** A timeout that says what the screen showed, so a stale label reads differently from a stalled write. */
    private fun waitOrShow(what: String, condition: () -> Boolean) {
        try { compose.waitUntilShowing(20_000, condition) }
        catch (timeout: androidx.compose.ui.test.ComposeTimeoutException) {
            throw androidx.compose.ui.test.ComposeTimeoutException("Never reached $what. On screen: ${compose.visibleTexts()} || Requests: ${FakeApi.recentRequests()}")
        }
    }
    /** Clicks the chosen node, scrolling only when THAT node (not merely some match) has a scroll
     *  ancestor: pinned footers and dialog buttons have none, and the same label may also appear
     *  in the scrolling screen behind a dialog. */
    private fun clickChosen(matcher: SemanticsMatcher, index: Int) {
        val all = compose.onAllNodes(matcher)
        val nodes = all.fetchSemanticsNodes()
        val position = if (index < 0) nodes.size - 1 else index
        val chosen = nodes[position].id
        val scrollable = compose.onAllNodes(matcher and hasAnyAncestor(hasScrollAction())).fetchSemanticsNodes().any { it.id == chosen }
        if (scrollable) all[position].performScrollTo()
        all[position].performClick()
    }
    private fun text(label: String, value: String) {
        compose.awaitText(label)
        val matcher = hasText(label, substring = false) and hasSetTextAction()
        val node = compose.onNode(matcher)
        if (compose.onAllNodes(matcher and hasAnyAncestor(hasScrollAction())).fetchSemanticsNodes().isNotEmpty()) node.performScrollTo()
        node.performTextReplacement(value)
    }
    // A disabled text field drops its SetText action and a disabled chip/toggle its OnClick, so
    // the locked state is matched by Disabled too — otherwise every correctly locked control was
    // reported as missing (the clinical cases failed the same way).
    private fun locked(label: String, value: String) {
        compose.onNode(hasText(label, substring = false) and (hasSetTextAction() or isNotEnabled()))
            .assertIsNotEnabled().assertTextContains(value)
    }
    private fun actionLocked(label: String) {
        compose.onAllNodes(hasText(label, substring = false) and (hasClickAction() or isNotEnabled())).onLast().assertIsNotEnabled()
    }
    private fun description(label: String, index: Int = -1) {
        val matcher = hasContentDescription(label)
        awaitNode(matcher)
        clickChosen(matcher, index)
    }
    @Test fun descriptionTargetsTheRequestedControlAndDefaultsToTheLast() {
        var selected = -1
        compose.renderScreen {
            androidx.compose.foundation.layout.Row {
                repeat(2) { index ->
                    androidx.compose.material3.IconButton(onClick = { selected = index }) {
                        androidx.compose.material3.Icon(androidx.compose.material.icons.Icons.Outlined.Close, "Fixture control")
                    }
                }
            }
        }
        description("Fixture control", 0)
        Assert.assertEquals(0, selected)
        description("Fixture control")
        Assert.assertEquals(1, selected)
    }
    private fun viewModel() { vm = compose.loggedInTestViewModel(repo, session) }

    private fun cases() = listOf(measurementCase(), measurementDaySheetCase()) + clinicalCases() + trackingCases() + peopleCases() + onboardingStepCases() + exerciseCases()

    // The composed launchers exercise the same source fixture and the real canonical editor.
    private fun composedHosts(): List<CreateRetryCase> {
        val all = cases()
        return listOf(
            "android/host-allergies-record" to source("AllergiesScreen", "AllergiesPersonContent", "createRecord"),
            "android/host-person-record" to source("PersonScreen", "PersonHealthSections", "createRecord", 2),
            "android/host-medical-history-record" to source("MedicalHistoryScreen", "MedicalHistoryContent", "createRecord"),
            "android/host-calendar-event" to source("CalendarScreen", "EventAgendaContent", "createEvent", 2),
            "android/host-exercise-class-booking" to source("ClassBookingDialog", "submit", "createEvent"),
            "android/host-onboarding-record" to source("OnboardingScreens", "OnboardRecordForm", "createRecord"),
        ).map { (id, sourceId) -> all.single { it.id == sourceId }.copy(id = id) }
    }
    private fun assertFrozenHost(id: String) {
        val site = composedHosts().single { it.id == id }
        site.mount(); site.fill(); site.lossAfterCommit(); site.submit()
        site.assertFieldsLocked()
        Assert.assertEquals(1, site.savedCount())
        site.changeLiveContext(); site.retry()
        Assert.assertEquals(2, site.wire().size)
        Assert.assertEquals(site.wire()[0], site.wire()[1])
        Assert.assertEquals(1, site.savedCount())
    }
    @Test fun allergyRecordHostRetriesFrozenDraft() = assertFrozenHost("android/host-allergies-record")
    @Test fun recordRetryPreservesInheritedPrivacy() = recordPrivacyRetry(null)
    @Test fun recordRetryPreservesPublicPrivacy() = recordPrivacyRetry(false)
    @Test fun recordRetryPreservesPrivatePrivacy() = recordPrivacyRetry(true)
    // Twin: Swift testRecordRetryPreservesPrivacy and web AddRecordDialog's privacy matrix.
    private fun recordPrivacyRetry(privacy: Boolean?) {
        api.on("$base/usage", if (privacy == null) "{}" else """{"default_private":$privacy}""",
            statusCode = if (privacy == null) 503 else 200)
        val site = composedHosts().single { it.id == "android/host-allergies-record" }
        site.mount(); site.fill()
        if (privacy != null) compose.waitUntilShowing(5_000) {
            compose.onAllNodesWithText("Uses the family privacy default.").fetchSemanticsNodes().isEmpty()
        }
        site.lossAfterCommit(); site.submit(); site.assertFieldsLocked()
        val first = site.wire().single()
        val body = com.google.gson.JsonParser.parseString(first.body).asJsonObject
        // An untouched "off" is left to the server, which applies the default as it is by then.
        if (privacy != true) Assert.assertFalse(body.has("exclude_from_processing"))
        else Assert.assertTrue(body["exclude_from_processing"].asBoolean)
        api.on("$base/usage", """{"default_private":${privacy != true}}""")
        site.changeLiveContext(); site.retry()
        Assert.assertEquals(listOf(first, first), site.wire())
        Assert.assertEquals(1, site.savedCount())
    }
    @Test fun personRecordHostRetriesFrozenDraft() = assertFrozenHost("android/host-person-record")
    @Test fun historyRecordHostRetriesFrozenDraft() = assertFrozenHost("android/host-medical-history-record")
    @Test fun calendarEventHostRetriesFrozenDraft() = assertFrozenHost("android/host-calendar-event")
    @Test fun classBookingHostRetriesFrozenDraft() = assertFrozenHost("android/host-exercise-class-booking")
    @Test fun onboardingRecordHostRetriesFrozenDraft() = assertFrozenHost("android/host-onboarding-record")

    /** A form's exit: its text button, or the close icon that carries the same label. */
    private fun closeForm(label: String) {
        if (compose.onAllNodes(hasText(label, substring = false) and hasClickAction()).fetchSemanticsNodes().isNotEmpty()) tap(label)
        else compose.onNodeWithContentDescription(label).performClick()
    }
    private fun recoverAfterReopen(id: String, launcher: String, close: String = "Cancel", launcherIndex: Int = -1, openMenu: String? = null) {
        val site = cases().single { it.id == id }
        site.mount(); site.fill(); site.lossAfterCommit(); site.submit()
        val first = site.wire().single()
        if (close == "Close" && compose.onAllNodesWithContentDescription("Close").fetchSemanticsNodes().isNotEmpty())
            compose.onNodeWithContentDescription("Close").performClick()
        else closeForm(close)
        tap("Leave form")
        compose.onNodeWithText("Retry", substring = false).assertDoesNotExist()
        openMenu?.let { tap(it) }
        tap(launcher, launcherIndex)
        site.assertFieldsLocked()
        compose.onNodeWithText("Retry", substring = false).assertIsEnabled()
        Assert.assertEquals(listOf(first), site.wire())
        site.retry()
        Assert.assertEquals(listOf(first, first), site.wire())
        Assert.assertEquals(1, site.savedCount())
        api.assertNoUnmatchedRequests()
    }
    // TWIN: iOS testClinicalCreatesSurviveEditingAnotherRow / web InsurancePage tab-retention tests.
    private fun clinicalCreateSurvivesEdit(id: String, endpoint: String, row: String, launcher: String, edit: String, detail: String? = null) {
        clinicalExtraReads = { api.on("$base/$endpoint", "[$row]") }
        val site = cases().single { it.id == id }
        site.mount(); site.fill(); site.lossAfterCommit(); site.submit()
        val first = site.wire().single()
        tap("Cancel"); tap("Leave form")
        if (detail != null) tap(detail)
        description(edit)
        tap("Cancel")
        // A detail that is a screen of its own has a Back control (a system Back does not reach it
        // here); one that is an inline section (genetics) has none and is already showing the list.
        if (detail != null && compose.onAllNodes(hasClickAction() and hasContentDescription("Back")).fetchSemanticsNodes().isNotEmpty()) tap("Back")
        if (endpoint == "insurance-claims") { tap("▾  Manage claims"); tap("▸  Manage claims") }
        if (endpoint == "medical-expenses") { tap("▾  Expenses & spending"); tap("▸  Expenses & spending") }
        tap(launcher)
        site.assertFieldsLocked()
        Assert.assertEquals(listOf(first), site.wire())
        site.retry()
        Assert.assertEquals(listOf(first, first), site.wire())
        Assert.assertEquals(1, site.savedCount())
    }
    @Test fun clinicalProviderCreateSurvivesEdit() = clinicalCreateSurvivesEdit(
        source("CareTeamScreen", "CareTeamContent", "createCareProvider"), "care-providers",
        """{"id":"existing","name":"Existing clinic","record_ids":[]}""", "Add provider", "Edit Existing clinic", "Existing clinic")
    @Test fun clinicalVariantCreateSurvivesEdit() = clinicalCreateSurvivesEdit(
        source("GeneticsScreen", "GeneticsPersonReadContent", "createGeneticVariant"), "genetic-variants",
        """{"id":"existing","member_id":"mem-1","gene":"EXISTING","exclude_from_processing":false}""", "Add variant", "Edit EXISTING", "EXISTING")
    @Test fun clinicalClaimCreateSurvivesEdit() = clinicalCreateSurvivesEdit(
        source("InsuranceScreen", "ClaimsTab", "createInsuranceClaim"), "insurance-claims",
        """{"id":"existing","provider":"Existing clinic","status":"submitted"}""", "Add claim", "Edit claim")
    @Test fun clinicalExpenseCreateSurvivesEdit() = clinicalCreateSurvivesEdit(
        source("InsuranceScreen", "ExpensesTab", "createMedicalExpense"), "medical-expenses",
        """{"id":"existing","expense_date":"2026-10-16","category":"copay","amount":1,"reimbursable":false}""", "Add expense", "Edit expense")
    @Test fun clinicalTreatmentCreateSurvivesEdit() = clinicalCreateSurvivesEdit(
        source("TreatmentScreen", "TreatmentContent", "createTreatmentCycle"), "treatment-cycles",
        """{"id":"existing","member_id":"mem-1","regimen":"Existing regimen","started_on":"2026-10-16","cycle_length_days":21,"status":"active"}""", "Add treatment", "Edit Existing regimen")

    /** A refusal the person can correct is on screen, without a Retry of the refused body. */
    private fun awaitCorrectableRefusal() {
        compose.awaitText("Check the fictional details")
        compose.onNodeWithText("Retry", substring = false).assertDoesNotExist()
    }
    private fun clinicalCorrectedSubjectSavesOnFirstTap(id: String) {
        val site = cases().single { it.id == id }
        site.mount(); site.fill(); clinicalRefusal.set(422); site.submitRaw()
        awaitCorrectableRefusal()
        val first = site.wire().single()
        tap("Fictional person")
        site.submitRaw()
        compose.waitUntilShowing(20_000) { site.wire().size == 2 }
        Assert.assertEquals(first.key, site.wire().last().key)
        Assert.assertEquals("mem-1", gson.fromJson(site.wire().last().body, com.google.gson.JsonObject::class.java)["member_id"].asString)
        Assert.assertEquals(1, site.savedCount())
    }
    @Test fun clinicalProviderCorrectedSubjectSavesOnFirstTap() = clinicalCorrectedSubjectSavesOnFirstTap(source("CareTeamScreen", "CareTeamContent", "createCareProvider"))
    @Test fun clinicalPolicyCorrectedSubjectSavesOnFirstTap() = clinicalCorrectedSubjectSavesOnFirstTap(source("InsuranceScreen", "InsuranceScreen", "createInsurancePolicy"))
    @Test fun clinicalClaimCorrectedSubjectSavesOnFirstTap() = clinicalCorrectedSubjectSavesOnFirstTap(source("InsuranceScreen", "ClaimsTab", "createInsuranceClaim"))
    @Test fun clinicalExpenseCorrectedSubjectSavesOnFirstTap() = clinicalCorrectedSubjectSavesOnFirstTap(source("InsuranceScreen", "ExpensesTab", "createMedicalExpense"))

    @Test fun clinicalInsuranceValidationDark150() {
        clinicalGolden = true
        val site = cases().single { it.id == source("InsuranceScreen", "ClaimsTab", "createInsuranceClaim") }
        site.mount(); site.fill(); clinicalRefusal.set(422); site.submitRaw()
        awaitCorrectableRefusal()
        compose.onNodeWithText("Fictional clinic").assertExists()
        compose.onNodeWithText("Provider (who billed)").assertIsEnabled()
        Assert.assertEquals(1, site.wire().size)
        Assert.assertEquals(0, site.savedCount())
        compose.captureDialog("w2b-insurance-validation-dark-150")
    }

    private fun clinicalCorrection(id: String, label: String, value: String) {
        val site = cases().single { it.id == id }
        site.mount(); site.fill(); clinicalRefusal.set(422); site.submitRaw()
        awaitCorrectableRefusal()
        compose.onNode(hasText(label) and hasSetTextAction()).assertIsEnabled().performTextReplacement(value)
        val acknowledgement = acknowledgement(id)
        val before = acknowledgement.baseline()
        site.submitRaw()
        compose.waitUntilShowing(20_000) { pumpMainLooper(); site.wire().size == 2 && acknowledgement.accepted(before) }
        Assert.assertEquals(site.wire()[0].key, site.wire()[1].key)
        Assert.assertNotEquals(site.wire()[0].body, site.wire()[1].body)
        Assert.assertEquals(1, site.savedCount())
    }
    @Test fun clinical_CareTeamScreen_createCareProvider_correction() = clinicalCorrection(source("CareTeamScreen", "CareTeamContent", "createCareProvider"), "Name", "Corrected clinician")
    @Test fun clinical_GeneticsScreen_createGeneticVariant_correction() = clinicalCorrection(source("GeneticsScreen", "GeneticsPersonReadContent", "createGeneticVariant"), "Gene", "BRCA2")
    @Test fun clinical_TreatmentScreen_createTreatmentCycle_correction() = clinicalCorrection(source("TreatmentScreen", "TreatmentContent", "createTreatmentCycle"), "Regimen", "Corrected regimen")
    @Test fun clinical_InsuranceScreen_createInsurancePolicy_correction() = clinicalCorrection(source("InsuranceScreen", "InsuranceScreen", "createInsurancePolicy"), "Insurer", "Corrected insurer")
    @Test fun clinical_InsuranceScreen_createInsuranceClaim_correction() = clinicalCorrection(source("InsuranceScreen", "ClaimsTab", "createInsuranceClaim"), "Provider (who billed)", "Corrected clinic")
    @Test fun clinical_InsuranceScreen_createMedicalExpense_correction() = clinicalCorrection(source("InsuranceScreen", "ExpensesTab", "createMedicalExpense"), "Amount", "43.5")
    @Test fun clinical_PersistedLabPanelDialog_createLabPanel_correction() = clinicalCorrection(source("PersistedLabPanelDialog", "PersistedLabPanelDialog", "createLabPanel"), "Value", "0.0000001")
    @Test fun clinical_PersistedAssessmentDialog_createAssessment_correction() = clinicalCorrection(source("PersistedAssessmentDialog", "PersistedAssessmentDialog", "createAssessment"), "Notes (optional)", "Corrected notes")
    @Test fun clinical_HubsScreen_createHub_correction() = clinicalCorrection(source("HubsScreen", "NewHubDialog", "createHub"), "Name", "Corrected hub")
    @Test fun clinical_ImmunizationsScreen_createImmunization_correction() = clinicalCorrection(source("ImmunizationsScreen", "ImmunizationsScreen", "createImmunization"), "Provider (optional)", "Corrected clinic")
    @Test fun clinical_PregnancyScreen_createPregnancy_correction() = clinicalCorrection(source("PregnancyScreen", "PregnancyContent", "createPregnancy"), "Notes (optional)", "Corrected notes")
    @Test fun clinical_MeasurementsScreen_createAnnotation_correction() = clinicalCorrection(source("MeasurementsScreen", "MeasurementsContent", "createAnnotation"), "Note (e.g. started insulin)", "Corrected note")

    private fun clinicalRefusal(id: String, status: Int) {
        val site = cases().single { it.id == id }
        site.mount(); site.fill()
        val owner = repo.tokens.refreshOwner()
        clinicalRefusal.set(status); site.submitRaw()
        compose.waitUntilShowing(20_000) { site.wire().size == 1 }
        Assert.assertEquals(0, site.savedCount())
        if (status == 404 || status == 409) {
            compose.awaitText(KEYED_WRITE_SPENT)
            tap("Start a new entry"); tap("Start new entry")
            Assert.assertEquals(1, site.wire().size)
        } else if (status == 422 && !id.contains("TravelScreen")) {
            // The form's own button sends it again, under the same key.
            awaitCorrectableRefusal()
            site.submitRaw()
            compose.waitUntilShowing(20_000) { site.savedCount() == 1 }
            Assert.assertEquals(site.wire()[0].key, site.wire()[1].key)
        } else {
            // A travel vaccine is one tap with nothing to correct, so its Retry stays.
            compose.awaitText("Retry")
            if (status == 403 && id.contains("PersistedLabPanelDialog")) {
                val first = site.wire().single()
                tap("Cancel"); tap("Leave form"); tap("Add lab panel")
                site.assertFieldsLocked()
                compose.onNodeWithText("Try again", substring = false).assertDoesNotExist()
                Assert.assertEquals(listOf(first), site.wire())
            }
            site.retry()
            Assert.assertEquals(site.wire()[0], site.wire()[1])
            Assert.assertEquals(1, site.savedCount())
        }
        Assert.assertEquals(owner, repo.tokens.refreshOwner())
    }
    private fun clinicalUnknownThenValidation(id: String) {
        val site = cases().single { it.id == id }
        site.mount(); site.fill(); site.lossAfterCommit(); site.submit()
        clinicalRefusal.set(422); tap("Retry")
        compose.waitUntilShowing(20_000) { site.wire().size == 2 }
        compose.awaitText(KEYED_WRITE_UNKNOWN); site.assertFieldsLocked()
        Assert.assertEquals(site.wire()[0], site.wire()[1])
        Assert.assertEquals(1, site.savedCount())
    }
    @Test fun geneticsPrivateSubjectSurvivesRetry() {
        val site = cases().single { it.id == source("GeneticsScreen", "GeneticsPersonReadContent", "createGeneticVariant") }
        site.mount(); site.fill(); site.lossAfterCommit(); site.submit(); site.changeLiveContext(); site.retry()
        val body = JsonParser.parseString(site.wire().last().body).asJsonObject
        Assert.assertTrue(body["exclude_from_processing"].asBoolean)
        Assert.assertEquals("mem-1", body["member_id"].asString)
        Assert.assertEquals(site.wire()[0], site.wire()[1])
    }
    @Test fun clinical_CareTeamScreen_createCareProvider_refusal403() = clinicalRefusal(source("CareTeamScreen", "CareTeamContent", "createCareProvider"), 403)
    @Test fun clinical_CareTeamScreen_createCareProvider_refusal404() = clinicalRefusal(source("CareTeamScreen", "CareTeamContent", "createCareProvider"), 404)
    @Test fun clinical_CareTeamScreen_createCareProvider_refusal409() = clinicalRefusal(source("CareTeamScreen", "CareTeamContent", "createCareProvider"), 409)
    @Test fun clinical_CareTeamScreen_createCareProvider_refusal422() = clinicalRefusal(source("CareTeamScreen", "CareTeamContent", "createCareProvider"), 422)
    @Test fun clinical_CareTeamScreen_createCareProvider_refusal429() = clinicalRefusal(source("CareTeamScreen", "CareTeamContent", "createCareProvider"), 429)
    @Test fun clinical_CareTeamScreen_createCareProvider_refusal503() = clinicalRefusal(source("CareTeamScreen", "CareTeamContent", "createCareProvider"), 503)
    @Test fun clinical_CareTeamScreen_createCareProvider_unknownThen422() = clinicalUnknownThenValidation(source("CareTeamScreen", "CareTeamContent", "createCareProvider"))
    @Test fun clinical_GeneticsScreen_createGeneticVariant_refusal403() = clinicalRefusal(source("GeneticsScreen", "GeneticsPersonReadContent", "createGeneticVariant"), 403)
    @Test fun clinical_GeneticsScreen_createGeneticVariant_refusal404() = clinicalRefusal(source("GeneticsScreen", "GeneticsPersonReadContent", "createGeneticVariant"), 404)
    @Test fun clinical_GeneticsScreen_createGeneticVariant_refusal409() = clinicalRefusal(source("GeneticsScreen", "GeneticsPersonReadContent", "createGeneticVariant"), 409)
    @Test fun clinical_GeneticsScreen_createGeneticVariant_refusal422() = clinicalRefusal(source("GeneticsScreen", "GeneticsPersonReadContent", "createGeneticVariant"), 422)
    @Test fun clinical_GeneticsScreen_createGeneticVariant_refusal429() = clinicalRefusal(source("GeneticsScreen", "GeneticsPersonReadContent", "createGeneticVariant"), 429)
    @Test fun clinical_GeneticsScreen_createGeneticVariant_refusal503() = clinicalRefusal(source("GeneticsScreen", "GeneticsPersonReadContent", "createGeneticVariant"), 503)
    @Test fun clinical_GeneticsScreen_createGeneticVariant_unknownThen422() = clinicalUnknownThenValidation(source("GeneticsScreen", "GeneticsPersonReadContent", "createGeneticVariant"))
    @Test fun clinical_TreatmentScreen_createTreatmentCycle_refusal403() = clinicalRefusal(source("TreatmentScreen", "TreatmentContent", "createTreatmentCycle"), 403)
    @Test fun clinical_TreatmentScreen_createTreatmentCycle_refusal404() = clinicalRefusal(source("TreatmentScreen", "TreatmentContent", "createTreatmentCycle"), 404)
    @Test fun clinical_TreatmentScreen_createTreatmentCycle_refusal409() = clinicalRefusal(source("TreatmentScreen", "TreatmentContent", "createTreatmentCycle"), 409)
    @Test fun clinical_TreatmentScreen_createTreatmentCycle_refusal422() = clinicalRefusal(source("TreatmentScreen", "TreatmentContent", "createTreatmentCycle"), 422)
    @Test fun clinical_TreatmentScreen_createTreatmentCycle_refusal429() = clinicalRefusal(source("TreatmentScreen", "TreatmentContent", "createTreatmentCycle"), 429)
    @Test fun clinical_TreatmentScreen_createTreatmentCycle_refusal503() = clinicalRefusal(source("TreatmentScreen", "TreatmentContent", "createTreatmentCycle"), 503)
    @Test fun clinical_TreatmentScreen_createTreatmentCycle_unknownThen422() = clinicalUnknownThenValidation(source("TreatmentScreen", "TreatmentContent", "createTreatmentCycle"))
    @Test fun clinical_InsuranceScreen_createInsurancePolicy_refusal403() = clinicalRefusal(source("InsuranceScreen", "InsuranceScreen", "createInsurancePolicy"), 403)
    @Test fun clinical_InsuranceScreen_createInsurancePolicy_refusal404() = clinicalRefusal(source("InsuranceScreen", "InsuranceScreen", "createInsurancePolicy"), 404)
    @Test fun clinical_InsuranceScreen_createInsurancePolicy_refusal409() = clinicalRefusal(source("InsuranceScreen", "InsuranceScreen", "createInsurancePolicy"), 409)
    @Test fun clinical_InsuranceScreen_createInsurancePolicy_refusal422() = clinicalRefusal(source("InsuranceScreen", "InsuranceScreen", "createInsurancePolicy"), 422)
    @Test fun clinical_InsuranceScreen_createInsurancePolicy_refusal429() = clinicalRefusal(source("InsuranceScreen", "InsuranceScreen", "createInsurancePolicy"), 429)
    @Test fun clinical_InsuranceScreen_createInsurancePolicy_refusal503() = clinicalRefusal(source("InsuranceScreen", "InsuranceScreen", "createInsurancePolicy"), 503)
    @Test fun clinical_InsuranceScreen_createInsurancePolicy_unknownThen422() = clinicalUnknownThenValidation(source("InsuranceScreen", "InsuranceScreen", "createInsurancePolicy"))
    @Test fun clinical_InsuranceScreen_createInsuranceClaim_refusal403() = clinicalRefusal(source("InsuranceScreen", "ClaimsTab", "createInsuranceClaim"), 403)
    @Test fun clinical_InsuranceScreen_createInsuranceClaim_refusal404() = clinicalRefusal(source("InsuranceScreen", "ClaimsTab", "createInsuranceClaim"), 404)
    @Test fun clinical_InsuranceScreen_createInsuranceClaim_refusal409() = clinicalRefusal(source("InsuranceScreen", "ClaimsTab", "createInsuranceClaim"), 409)
    @Test fun clinical_InsuranceScreen_createInsuranceClaim_refusal422() = clinicalRefusal(source("InsuranceScreen", "ClaimsTab", "createInsuranceClaim"), 422)
    @Test fun clinical_InsuranceScreen_createInsuranceClaim_refusal429() = clinicalRefusal(source("InsuranceScreen", "ClaimsTab", "createInsuranceClaim"), 429)
    @Test fun clinical_InsuranceScreen_createInsuranceClaim_refusal503() = clinicalRefusal(source("InsuranceScreen", "ClaimsTab", "createInsuranceClaim"), 503)
    @Test fun clinical_InsuranceScreen_createInsuranceClaim_unknownThen422() = clinicalUnknownThenValidation(source("InsuranceScreen", "ClaimsTab", "createInsuranceClaim"))
    @Test fun clinical_InsuranceScreen_createMedicalExpense_refusal403() = clinicalRefusal(source("InsuranceScreen", "ExpensesTab", "createMedicalExpense"), 403)
    @Test fun clinical_InsuranceScreen_createMedicalExpense_refusal404() = clinicalRefusal(source("InsuranceScreen", "ExpensesTab", "createMedicalExpense"), 404)
    @Test fun clinical_InsuranceScreen_createMedicalExpense_refusal409() = clinicalRefusal(source("InsuranceScreen", "ExpensesTab", "createMedicalExpense"), 409)
    @Test fun clinical_InsuranceScreen_createMedicalExpense_refusal422() = clinicalRefusal(source("InsuranceScreen", "ExpensesTab", "createMedicalExpense"), 422)
    @Test fun clinical_InsuranceScreen_createMedicalExpense_refusal429() = clinicalRefusal(source("InsuranceScreen", "ExpensesTab", "createMedicalExpense"), 429)
    @Test fun clinical_InsuranceScreen_createMedicalExpense_refusal503() = clinicalRefusal(source("InsuranceScreen", "ExpensesTab", "createMedicalExpense"), 503)
    @Test fun clinical_InsuranceScreen_createMedicalExpense_unknownThen422() = clinicalUnknownThenValidation(source("InsuranceScreen", "ExpensesTab", "createMedicalExpense"))
    @Test fun clinical_PersistedLabPanelDialog_createLabPanel_refusal403() = clinicalRefusal(source("PersistedLabPanelDialog", "PersistedLabPanelDialog", "createLabPanel"), 403)
    @Test fun clinical_PersistedLabPanelDialog_createLabPanel_refusal404() = clinicalRefusal(source("PersistedLabPanelDialog", "PersistedLabPanelDialog", "createLabPanel"), 404)
    @Test fun clinical_PersistedLabPanelDialog_createLabPanel_refusal409() = clinicalRefusal(source("PersistedLabPanelDialog", "PersistedLabPanelDialog", "createLabPanel"), 409)
    @Test fun clinical_PersistedLabPanelDialog_createLabPanel_refusal422() = clinicalRefusal(source("PersistedLabPanelDialog", "PersistedLabPanelDialog", "createLabPanel"), 422)
    @Test fun clinical_PersistedLabPanelDialog_createLabPanel_refusal429() = clinicalRefusal(source("PersistedLabPanelDialog", "PersistedLabPanelDialog", "createLabPanel"), 429)
    @Test fun clinical_PersistedLabPanelDialog_createLabPanel_refusal503() = clinicalRefusal(source("PersistedLabPanelDialog", "PersistedLabPanelDialog", "createLabPanel"), 503)
    @Test fun clinical_PersistedLabPanelDialog_createLabPanel_unknownThen422() = clinicalUnknownThenValidation(source("PersistedLabPanelDialog", "PersistedLabPanelDialog", "createLabPanel"))
    @Test fun clinical_PersistedAssessmentDialog_createAssessment_refusal403() = clinicalRefusal(source("PersistedAssessmentDialog", "PersistedAssessmentDialog", "createAssessment"), 403)
    @Test fun clinical_PersistedAssessmentDialog_createAssessment_refusal404() = clinicalRefusal(source("PersistedAssessmentDialog", "PersistedAssessmentDialog", "createAssessment"), 404)
    @Test fun clinical_PersistedAssessmentDialog_createAssessment_refusal409() = clinicalRefusal(source("PersistedAssessmentDialog", "PersistedAssessmentDialog", "createAssessment"), 409)
    @Test fun clinical_PersistedAssessmentDialog_createAssessment_refusal422() = clinicalRefusal(source("PersistedAssessmentDialog", "PersistedAssessmentDialog", "createAssessment"), 422)
    @Test fun clinical_PersistedAssessmentDialog_createAssessment_refusal429() = clinicalRefusal(source("PersistedAssessmentDialog", "PersistedAssessmentDialog", "createAssessment"), 429)
    @Test fun clinical_PersistedAssessmentDialog_createAssessment_refusal503() = clinicalRefusal(source("PersistedAssessmentDialog", "PersistedAssessmentDialog", "createAssessment"), 503)
    @Test fun clinical_PersistedAssessmentDialog_createAssessment_unknownThen422() = clinicalUnknownThenValidation(source("PersistedAssessmentDialog", "PersistedAssessmentDialog", "createAssessment"))
    @Test fun clinical_ImmunizationsScreen_createImmunization_refusal403() = clinicalRefusal(source("ImmunizationsScreen", "ImmunizationsScreen", "createImmunization"), 403)
    @Test fun clinical_ImmunizationsScreen_createImmunization_refusal404() = clinicalRefusal(source("ImmunizationsScreen", "ImmunizationsScreen", "createImmunization"), 404)
    @Test fun clinical_ImmunizationsScreen_createImmunization_refusal409() = clinicalRefusal(source("ImmunizationsScreen", "ImmunizationsScreen", "createImmunization"), 409)
    @Test fun clinical_ImmunizationsScreen_createImmunization_refusal422() = clinicalRefusal(source("ImmunizationsScreen", "ImmunizationsScreen", "createImmunization"), 422)
    @Test fun clinical_ImmunizationsScreen_createImmunization_refusal429() = clinicalRefusal(source("ImmunizationsScreen", "ImmunizationsScreen", "createImmunization"), 429)
    @Test fun clinical_ImmunizationsScreen_createImmunization_refusal503() = clinicalRefusal(source("ImmunizationsScreen", "ImmunizationsScreen", "createImmunization"), 503)
    @Test fun clinical_ImmunizationsScreen_createImmunization_unknownThen422() = clinicalUnknownThenValidation(source("ImmunizationsScreen", "ImmunizationsScreen", "createImmunization"))
    @Test fun clinical_TravelScreen_createImmunization_refusal403() = clinicalRefusal(source("TravelScreen", "TravelScreen", "createImmunization"), 403)
    @Test fun clinical_TravelScreen_createImmunization_refusal404() = clinicalRefusal(source("TravelScreen", "TravelScreen", "createImmunization"), 404)
    @Test fun clinical_TravelScreen_createImmunization_refusal409() = clinicalRefusal(source("TravelScreen", "TravelScreen", "createImmunization"), 409)
    @Test fun clinical_TravelScreen_createImmunization_refusal422() = clinicalRefusal(source("TravelScreen", "TravelScreen", "createImmunization"), 422)
    @Test fun clinical_TravelScreen_createImmunization_refusal429() = clinicalRefusal(source("TravelScreen", "TravelScreen", "createImmunization"), 429)
    @Test fun clinical_TravelScreen_createImmunization_refusal503() = clinicalRefusal(source("TravelScreen", "TravelScreen", "createImmunization"), 503)
    @Test fun clinical_TravelScreen_createImmunization_unknownThen422() = clinicalUnknownThenValidation(source("TravelScreen", "TravelScreen", "createImmunization"))
    @Test fun clinical_PregnancyScreen_createPregnancy_refusal403() = clinicalRefusal(source("PregnancyScreen", "PregnancyContent", "createPregnancy"), 403)
    @Test fun clinical_PregnancyScreen_createPregnancy_refusal404() = clinicalRefusal(source("PregnancyScreen", "PregnancyContent", "createPregnancy"), 404)
    @Test fun clinical_PregnancyScreen_createPregnancy_refusal409() = clinicalRefusal(source("PregnancyScreen", "PregnancyContent", "createPregnancy"), 409)
    @Test fun clinical_PregnancyScreen_createPregnancy_refusal422() = clinicalRefusal(source("PregnancyScreen", "PregnancyContent", "createPregnancy"), 422)
    @Test fun clinical_PregnancyScreen_createPregnancy_refusal429() = clinicalRefusal(source("PregnancyScreen", "PregnancyContent", "createPregnancy"), 429)
    @Test fun clinical_PregnancyScreen_createPregnancy_refusal503() = clinicalRefusal(source("PregnancyScreen", "PregnancyContent", "createPregnancy"), 503)
    @Test fun clinical_PregnancyScreen_createPregnancy_unknownThen422() = clinicalUnknownThenValidation(source("PregnancyScreen", "PregnancyContent", "createPregnancy"))
    @Test fun clinical_MeasurementsScreen_createAnnotation_refusal403() = clinicalRefusal(source("MeasurementsScreen", "MeasurementsContent", "createAnnotation"), 403)
    @Test fun clinical_MeasurementsScreen_createAnnotation_refusal404() = clinicalRefusal(source("MeasurementsScreen", "MeasurementsContent", "createAnnotation"), 404)
    @Test fun clinical_MeasurementsScreen_createAnnotation_refusal409() = clinicalRefusal(source("MeasurementsScreen", "MeasurementsContent", "createAnnotation"), 409)
    @Test fun clinical_MeasurementsScreen_createAnnotation_refusal422() = clinicalRefusal(source("MeasurementsScreen", "MeasurementsContent", "createAnnotation"), 422)
    @Test fun clinical_MeasurementsScreen_createAnnotation_refusal429() = clinicalRefusal(source("MeasurementsScreen", "MeasurementsContent", "createAnnotation"), 429)
    @Test fun clinical_MeasurementsScreen_createAnnotation_refusal503() = clinicalRefusal(source("MeasurementsScreen", "MeasurementsContent", "createAnnotation"), 503)
    @Test fun clinical_MeasurementsScreen_createAnnotation_unknownThen422() = clinicalUnknownThenValidation(source("MeasurementsScreen", "MeasurementsContent", "createAnnotation"))
    @Test fun clinical_HubsScreen_createHub_refusal403() = clinicalRefusal(source("HubsScreen", "NewHubDialog", "createHub"), 403)
    @Test fun clinical_HubsScreen_createHub_refusal404() = clinicalRefusal(source("HubsScreen", "NewHubDialog", "createHub"), 404)
    @Test fun clinical_HubsScreen_createHub_refusal409() = clinicalRefusal(source("HubsScreen", "NewHubDialog", "createHub"), 409)
    @Test fun clinical_HubsScreen_createHub_refusal422() = clinicalRefusal(source("HubsScreen", "NewHubDialog", "createHub"), 422)
    @Test fun clinical_HubsScreen_createHub_refusal429() = clinicalRefusal(source("HubsScreen", "NewHubDialog", "createHub"), 429)
    @Test fun clinical_HubsScreen_createHub_refusal503() = clinicalRefusal(source("HubsScreen", "NewHubDialog", "createHub"), 503)
    @Test fun clinical_HubsScreen_createHub_unknownThen422() = clinicalUnknownThenValidation(source("HubsScreen", "NewHubDialog", "createHub"))

    private fun rotateCreateHost() {
        val activity = requireNotNull(restoreActivity)
        org.robolectric.util.ReflectionHelpers.setField(activity, "mChangingConfigurations", true)
        try { requireNotNull(restoration).emulateSavedInstanceStateRestore() }
        finally { org.robolectric.util.ReflectionHelpers.setField(activity, "mChangingConfigurations", false) }
    }
    private fun retainedAfterRotation(id: String) {
        restoration = androidx.compose.ui.test.junit4.StateRestorationTester(compose)
        val site = cases().single { it.id == id }
        site.mount(); site.fill(); site.lossAfterCommit(); site.submit()
        val original = site.wire().single()
        rotateCreateHost()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        site.assertFieldsLocked(); site.retry()
        Assert.assertEquals(listOf(original, original), site.wire())
        Assert.assertEquals(1, site.savedCount())
    }
    @Test fun treeMemberAttemptSurvivesConfigurationRecreation() = retainedAfterRotation(
        source("TreeScreen", "TreeContent", "createMember"))
    @Test fun calendarAttemptSurvivesConfigurationRecreation() = retainedAfterRotation(
        source("CalendarScreen", "EventAgendaContent", "createEvent", 2))

    @Test fun heldTreeMemberReceiptIsOneAtomicRequestAfterRotation() {
        restoration = androidx.compose.ui.test.junit4.StateRestorationTester(compose)
        val site = cases().single { it.id == source("TreeScreen", "TreeContent", "createMember") }
        site.mount(); site.fill()
        val release = java.util.concurrent.CountDownLatch(1)
        heldCreateResponse = release
        try {
            tap("Add Fictional")
            compose.waitUntilShowing(5_000) { site.wire().size == 1 }
            rotateCreateHost()
            compose.onNodeWithText("Full name").assertIsNotEnabled()
        } finally { heldCreateResponse = null; release.countDown() }
        compose.waitUntilShowing(10_000) { absent("Full name") }
        Assert.assertEquals(1, site.wire().size)
        // The relationship rides in the member POST; no second edge request.
        assertWriteCount("members", 1); assertWriteCount("relationships", 0)
        Assert.assertTrue(site.wire().single().body.contains("\"relationship\""))
    }

    @Test fun memberDraftSurvivesHideAndReopen() = recoverAfterReopen(
        source("TreeScreen", "TreeContent", "createMember"), "Add a person")
    @Test fun relationshipDraftSurvivesHideAndReopen() = recoverAfterReopen(
        source("PersonScreen", "PersonScreen", "createRelationship"), "Add relationship")

    @Test fun allergyDraftSurvivesHideAndReopen() = recoverAfterReopen(
        source("AllergiesScreen", "AllergiesPersonContent", "createRecord"), "Add allergy or intolerance")
    @Test fun historyDraftSurvivesHideAndReopen() = recoverAfterReopen(
        source("MedicalHistoryScreen", "MedicalHistoryContent", "createRecord"), "Add a record")
    @Test fun personRecordDraftSurvivesHideAndReopen() = recoverAfterReopen(
        source("PersonScreen", "PersonHealthSections", "createRecord", 2), "Add record")

    @Test fun onboardingMemberDraftSurvivesHideAndReopen() = recoverAfterReopen(
        source("OnboardingScreens", "OnboardMemberForm", "createMember"), "Reopen setup", "Finish later")
    @Test fun onboardingRecordDraftSurvivesHideAndReopen() = recoverAfterReopen(
        source("OnboardingScreens", "OnboardRecordForm", "createRecord"), "Reopen setup", "Finish later")

    @Test fun calendarEventDraftSurvivesHideAndReopen() = recoverAfterReopen(
        source("CalendarScreen", "EventAgendaContent", "createEvent", 2), "Add an event", "Close")
    @Test fun classBookingDraftSurvivesHideAndReopen() = recoverAfterReopen(
        source("ClassBookingDialog", "submit", "createEvent"), "Book a class", "Close")

    @Test fun resolvedEventSurvivesHideAndReopen() = recoverAfterReopen(
        source("CalendarScreen", "EventAgendaContent", "resolveEvent"), "Fictional appointment", "Close")
    @Test fun rescheduledEventSurvivesHideAndReopen() = recoverAfterReopen(
        source("CalendarScreen", "EventAgendaContent", "createEvent", 1), "Fictional appointment", "Close")

    @Test fun lostSleepReminderCannotBeUnlockedByEditingTheSchedule() {
        val site = cases().single { it.id == source("SleepScreen", "ScopedSleepScreen", "createEvent") }
        site.mount(); site.fill(); site.lossAfterCommit(); site.submit()
        val original = site.wire().single()
        compose.onNodeWithText("Edit schedule").assertIsNotEnabled().tapEvenIfDisabled()
        compose.onNodeWithText("Retry reminder").assertIsNotEnabled()
        site.assertFieldsLocked(); site.retry()
        Assert.assertEquals(listOf(original, original), site.wire())
        Assert.assertEquals(1, site.savedCount())
    }

    @Test fun declinedRetakeDoesNotReopenFromReminders() {
        val site = cases().single { it.id == source("AssessmentsScreen", "PersistedRetakeDialog", "createEvent") }
        site.mount(); site.fill(); tap("No thanks"); tap("Reminders")
        compose.awaitText("Assessment reminders")
        compose.onNodeWithText("Track PHQ-9 over time?").assertDoesNotExist()
        Assert.assertTrue(site.wire().isEmpty())
    }

    @Test fun personSectionClearsADeclinedRetakeAndRetiresItOnPersonChange() {
        assessmentReads()
        api.onMethod("$base/assessments", "POST", assessmentReply, 201)
        val member = androidx.compose.runtime.mutableStateOf("mem-1")
        compose.renderScreen { AssessmentsPersonSection(repo, FAMILY_ID, member.value, editable = true) }
        // The button is on screen, disabled, until the catalogue read lands, and a tap on a disabled
        // button does nothing: `tap` alone fired it early under load and then waited 20 s for a list
        // that never opened.
        awaitNode(hasText("Take questionnaire") and isEnabled())
        tap("Take questionnaire"); tap("Fictional questionnaire"); tap("Selected answer"); tap("Save")
        compose.awaitText("Track PHQ-9 over time?"); tap("No thanks")
        compose.onNodeWithText("Continue reminder").assertDoesNotExist()
        tap("Take questionnaire"); tap("Fictional questionnaire"); tap("Selected answer"); tap("Save")
        compose.awaitText("Track PHQ-9 over time?")
        compose.runOnIdle { member.value = "mem-2" }
        compose.onNodeWithText("Track PHQ-9 over time?").assertDoesNotExist()
        compose.onNodeWithText("Continue reminder").assertDoesNotExist()
        Assert.assertEquals(0, api.requests.count { it == "POST $base/events" })
    }

    @Test fun unresolvedRetakeCannotBeOverwrittenByAnotherAssessment() {
        val site = cases().single { it.id == source("AssessmentsScreen", "PersistedRetakeDialog", "createEvent") }
        site.mount(); site.fill(); site.lossAfterCommit(); site.submit()
        val original = site.wire().single()
        tap("No thanks"); tap("Leave form")
        tap("Take questionnaire"); tap("Fictional questionnaire"); tap("Selected answer"); tap("Save")
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("Every month").assertIsNotEnabled()
        Assert.assertEquals(listOf(original), site.wire())
        tap("Retry")
        compose.waitUntilShowing(5_000) { site.wire().size == 2 }
        Assert.assertEquals(listOf(original, original), site.wire())
        Assert.assertEquals(1, site.savedCount())
    }

    @Test fun retainedRetakeBelongsOnlyToItsOriginalPerson() {
        val site = cases().single { it.id == source("AssessmentsScreen", "PersistedRetakeDialog", "createEvent") }
        site.mount(); site.fill(); site.lossAfterCommit(); site.submit()
        tap("No thanks"); tap("Leave form")
        api.on("$base/members", gson.toJson(listOf(MemberDto("mem-1", "Fictional person"), MemberDto("mem-2", "Other person"))))
        compose.runOnIdle { ActivePerson.memberId = "mem-2" }
        compose.awaitText("Selected answer"); tap("Cancel")
        tap("Reminders")
        compose.awaitText("Assessment reminders")
        compose.onNodeWithText("Track PHQ-9 over time?").assertDoesNotExist()
        compose.onNodeWithText(KEYED_WRITE_UNKNOWN).assertDoesNotExist()
        Assert.assertEquals(1, site.wire().size)
    }

    @Test fun parkedVoiceRequiresReviewBeforeStartingANewEntry() {
        val site = cases().single { it.id == source("VoiceAssistant", "confirm", "voiceIntentApplyBatch") }
        site.mount(); site.fill(); site.lossAfterCommit(); site.submit()
        api.onMethodResponse("$base/voice-intent/apply-batch", "POST") {
            MockResponse().setResponseCode(409).setHeader("Content-Type", "application/json").setBody("{}")
        }
        tap("Retry"); compose.awaitText(KEYED_WRITE_SPENT)
        val sends = api.requests.count { it == "POST $base/voice-intent/apply-batch" }
        tap("Start a new entry"); tap("Keep this entry")
        site.assertFieldsLocked()
        tap("Start a new entry"); tap("Start new entry")
        compose.onNodeWithText(KEYED_WRITE_SPENT).assertDoesNotExist()
        Assert.assertEquals(sends, api.requests.count { it == "POST $base/voice-intent/apply-batch" })
        compose.onNodeWithTag("voice-confirm-save").assertIsEnabled()
    }

    @Test fun assessmentReminderDraftSurvivesHideAndReopen() = recoverAfterReopen(
        source("AssessmentsScreen", "ScopedAssessmentsScreen", "createEvent"), "Reminders")
    @Test fun assessmentRetakeDraftSurvivesHideAndReopen() = recoverAfterReopen(
        source("AssessmentsScreen", "PersistedRetakeDialog", "createEvent"), "Reminders", "No thanks")
    @Test fun screeningDraftSurvivesHideAndReopen() = recoverAfterReopen(
        source("ScreeningScreen", "ScreeningScreen", "createEvent"), "Schedule", launcherIndex = 0)

    @Test fun intakeDraftSurvivesHideAndReopen() = recoverAfterReopen(
        source("IntakeWizard", "IntakeWizardBody", "submitIntake"), "Reopen intake", "Close")

    @Test fun voiceDraftSurvivesHideAndReopen() = recoverAfterReopen(
        source("VoiceAssistant", "confirm", "voiceIntentApplyBatch"), "Reopen voice")

    @Test fun parkedVoiceCanLeaveAndReopenWithoutSendingAgain() {
        val site = cases().single { it.id == source("VoiceAssistant", "confirm", "voiceIntentApplyBatch") }
        site.mount(); site.fill(); site.lossAfterCommit(); site.submit()
        api.onMethodResponse("$base/voice-intent/apply-batch", "POST") {
            okhttp3.mockwebserver.MockResponse().setResponseCode(409).setHeader("Content-Type", "application/json")
                .setBody("""{"detail":"Fixture spent attempt"}""")
        }
        tap("Retry"); compose.awaitText(KEYED_WRITE_SPENT)
        val sends = api.requests.count { it == "POST $base/voice-intent/apply-batch" }
        closeForm("Cancel"); tap("Leave form")
        compose.onNodeWithText(KEYED_WRITE_SPENT).assertDoesNotExist()
        tap("Reopen voice")
        compose.awaitText(KEYED_WRITE_SPENT)
        compose.onNodeWithText("Retry", substring = false).assertDoesNotExist()
        site.assertFieldsLocked()
        Assert.assertEquals(sends, api.requests.count { it == "POST $base/voice-intent/apply-batch" })
        closeForm("Cancel"); tap("Leave form")
    }

    @Test fun invitationDraftSurvivesHideAndReopen() = recoverAfterReopen(
        source("UsersScreen", "UsersScreen", "inviteMember"), "Invite")
    // "Give login access" is an item of the person's Manage menu.
    @Test fun loginInviteDraftSurvivesHideAndReopen() = recoverAfterReopen(
        source("PersonScreen", "GiveLoginAccessDialog", "inviteMember"), "Give login access", openMenu = "Manage")

    private fun recover(id: String) = recover(cases().single { it.id == id })
    private fun recover(site: CreateRetryCase) {
        try {
            site.mount(); site.fill(); site.lossAfterCommit(); site.submit()
            Assert.assertEquals(site.id, 1, site.savedCount()); site.assertFieldsLocked()
            compose.onNodeWithText("Retry", substring = false).assertIsEnabled()
            site.changeLiveContext(); site.assertFieldsLocked(); site.retry()
            val sent = site.wire()
            Assert.assertEquals(site.id, 2, sent.size)
            Assert.assertTrue(site.id, sent[0].key.isNotBlank())
            Assert.assertEquals(site.id, sent[0], sent[1]); Assert.assertEquals(site.id, 1, site.savedCount())
            api.assertNoUnmatchedRequests()
        } catch (failure: Throwable) {
            throw AssertionError("${site.group}/${site.id}: ${failure.message}", failure)
        }
    }
    @Test fun trackingMeasurement() = recover(source("AddMeasurementDialog", "AddMeasurementDialog", "logMeasurement"))
    @Test fun trackingMeasurementDaySheet() = recover(source("MeasurementDaySheet", "MeasurementDaySheet", "logMeasurement"))

    // Explicit JUnit entry points: one RED domain cannot prevent another source site running.
    @Test fun retry_AllergiesScreen_AllergiesPersonContent_createRecord_1() = recover(source("AllergiesScreen", "AllergiesPersonContent", "createRecord", 1))
    @Test fun retry_AssessmentsScreen_MoodCheckinCard_logMeasurement_1() = recover(source("AssessmentsScreen", "MoodCheckinCard", "logMeasurement", 1))
    @Test fun retry_AssessmentsScreen_PersistedRetakeDialog_createEvent_1() = recover(source("AssessmentsScreen", "PersistedRetakeDialog", "createEvent", 1))
    @Test fun retry_AssessmentsScreen_ScopedAssessmentsScreen_createEvent_1() = recover(source("AssessmentsScreen", "ScopedAssessmentsScreen", "createEvent", 1))
    @Test fun retry_CalendarScreen_EventAgendaContent_createEvent_1() = recover(source("CalendarScreen", "EventAgendaContent", "createEvent", 1))
    @Test fun retry_CalendarScreen_EventAgendaContent_createEvent_2() = recover(source("CalendarScreen", "EventAgendaContent", "createEvent", 2))
    @Test fun retry_CalendarScreen_EventAgendaContent_resolveEvent_1() = recover(source("CalendarScreen", "EventAgendaContent", "resolveEvent", 1))
    @Test fun retry_CareTeamScreen_CareTeamContent_createCareProvider_1() = recover(source("CareTeamScreen", "CareTeamContent", "createCareProvider", 1))
    @Test fun retry_ClassBookingDialog_submit_createEvent_1() = recover(source("ClassBookingDialog", "submit", "createEvent", 1))
    @Test fun retry_CycleScreen_CycleContent_createEvent_1() = recover(source("CycleScreen", "CycleContent", "createEvent", 1))
    @Test fun retry_CycleScreen_CycleContent_logCycleDay_1() = recover(source("CycleScreen", "CycleContent", "logCycleDay", 1))
    @Test fun retry_Documents_DocumentsContent_uploadCollection_1() = recover(source("Documents", "DocumentsContent", "uploadCollection", 1))
    @Test fun retry_Documents_DocumentsContent_uploadDocument_1() = recover(source("Documents", "DocumentsContent", "uploadDocument", 1))
    @Test fun retry_EpisodesScreen_EpisodesScreen_logEpisode_1() = recover(source("EpisodesScreen", "EpisodesScreen", "logEpisode", 1))
    @Test fun retry_ExerciseScreen_ExerciseScreen_copyRoutine_1() = recover(source("ExerciseScreen", "ExerciseScreen", "copyRoutine", 1))
    @Test fun retry_ExerciseScreen_ExerciseScreen_createWorkoutPlan_1() = recover(source("ExerciseScreen", "ExerciseScreen", "createWorkoutPlan", 1))
    @Test fun retry_ExerciseScreen_ExerciseScreen_resolveEvent_1() = recover(source("ExerciseScreen", "ExerciseScreen", "resolveEvent", 1))
    @Test fun retry_ExerciseScreen_GpsRecorderCard_saveTrack_1() = recover(source("ExerciseScreen", "GpsRecorderCard", "saveTrack", 1))
    @Test fun retry_ExerciseScreen_GpsRecorderCard_saveTrack_2() = recover(source("ExerciseScreen", "GpsRecorderCard", "saveTrack", 2))
    @Test fun retry_ExerciseScreen_WorkoutEditorDialog_createExercise_1() = recover(source("ExerciseScreen", "WorkoutEditorDialog", "createExercise", 1))
    @Test fun retry_ExerciseScreen_WorkoutEditorDialog_createRoutine_1() = recover(source("ExerciseScreen", "WorkoutEditorDialog", "createRoutine", 1))
    @Test fun retry_ExerciseScreen_WorkoutEditorDialog_replaceRoutine_1() = recover(source("ExerciseScreen", "WorkoutEditorDialog", "replaceRoutine", 1))
    @Test fun retry_ExerciseScreen_WorkoutEditorDialog_replaceRoutine_2() = recover(source("ExerciseScreen", "WorkoutEditorDialog", "replaceRoutine", 2))
    @Test fun retry_ExerciseScreen_WorkoutEditorDialog_saveSession_1() = recover(source("ExerciseScreen", "WorkoutEditorDialog", "saveSession", 1))
    @Test fun retry_ExerciseScreen_WorkoutEditorDialog_saveSession_2() = recover(source("ExerciseScreen", "WorkoutEditorDialog", "saveSession", 2))
    @Test fun retry_ExerciseScreen_WorkoutEditorDialog_saveSession_3() = recover(source("ExerciseScreen", "WorkoutEditorDialog", "saveSession", 3))
    @Test fun retry_ExerciseScreen_replaceRoutine_createRoutine_1() = recover(source("ExerciseScreen", "replaceRoutine", "createRoutine", 1))
    @Test fun retry_ExerciseScreen_saveSession_logWorkout_1() = recover(source("ExerciseScreen", "saveSession", "logWorkout", 1))
    @Test fun retry_ExerciseScreen_saveTrack_logWorkout_1() = recover(source("ExerciseScreen", "saveTrack", "logWorkout", 1))
    @Test fun retry_FoodEstimate_EstimateTab_logFoodBatch_1() = recover(source("FoodEstimate", "EstimateTab", "logFoodBatch", 1))
    @Test fun retry_FoodEstimate_EstimateTab_upload_1() = recover(source("FoodEstimate", "EstimateTab", "upload", 1))
    @Test fun retry_FoodEstimate_EstimateTab_upload_2() = recover(source("FoodEstimate", "EstimateTab", "upload", 2))
    @Test fun retry_FoodEstimate_upload_uploadMealPhoto_1() = recover(source("FoodEstimate", "upload", "uploadMealPhoto", 1))
    @Test fun retry_GeneticsScreen_GeneticsPersonReadContent_createGeneticVariant_1() = recover(source("GeneticsScreen", "GeneticsPersonReadContent", "createGeneticVariant", 1))
    @Test fun retry_HubPanels_HubScreeningBody_createEvent_1() = recover(source("HubPanels", "HubScreeningBody", "createEvent", 1))
    @Test fun retry_HubPanels_StandTestPanel_logStandTest_1() = recover(source("HubPanels", "StandTestPanel", "logStandTest", 1))
    @Test fun retry_HubPanels_TriggersPanel_createEvent_1() = recover(source("HubPanels", "TriggersPanel", "createEvent", 1))
    @Test fun retry_HubPanels_TriggersPanel_logCheckin_1() = recover(source("HubPanels", "TriggersPanel", "logCheckin", 1))
    @Test fun retry_HubPanels_TriggersPanel_logEpisode_1() = recover(source("HubPanels", "TriggersPanel", "logEpisode", 1))
    @Test fun retry_HubsScreen_NewHubDialog_createHub_1() = recover(source("HubsScreen", "NewHubDialog", "createHub", 1))
    @Test fun retry_ImmunizationsScreen_ImmunizationsScreen_createImmunization_1() = recover(source("ImmunizationsScreen", "ImmunizationsScreen", "createImmunization", 1))
    @Test fun retry_ImmunizationsScreen_ImmunizationsScreen_markGiven_1() = recover(source("ImmunizationsScreen", "ImmunizationsScreen", "markGiven", 1))
    @Test fun retry_ImmunizationsScreen_markGiven_createImmunization_1() = recover(source("ImmunizationsScreen", "markGiven", "createImmunization", 1))
    @Test fun retry_InsuranceScreen_ClaimsTab_createInsuranceClaim_1() = recover(source("InsuranceScreen", "ClaimsTab", "createInsuranceClaim", 1))
    @Test fun retry_InsuranceScreen_ExpensesTab_createMedicalExpense_1() = recover(source("InsuranceScreen", "ExpensesTab", "createMedicalExpense", 1))
    @Test fun retry_InsuranceScreen_InsuranceScreen_createInsurancePolicy_1() = recover(source("InsuranceScreen", "InsuranceScreen", "createInsurancePolicy", 1))
    @Test fun retry_InsuranceScreen_PoliciesTab_addRenewalReminder_1() = recover(source("InsuranceScreen", "PoliciesTab", "addRenewalReminder", 1))
    @Test fun retry_InsuranceScreen_addRenewalReminder_createEvent_1() = recover(source("InsuranceScreen", "addRenewalReminder", "createEvent", 1))
    @Test fun retry_IntakeWizard_IntakeWizardBody_submitIntake_1() = recover(source("IntakeWizard", "IntakeWizardBody", "submitIntake", 1))
    @Test fun retry_JournalScreen_save_saveJournalEntry_1() = recover(source("JournalScreen", "save", "saveJournalEntry", 1))
    @Test fun retry_MainViewModel_doseLogFor_logSupplementIntake_1() = recover(source("MainViewModel", "doseLogFor", "logSupplementIntake", 1))
    /** The quick-add "Log a dose" sheet no longer has its own sender —
     *  its form body becomes ONE frozen attempt of the checklist's keyed sender (doseLogFor), so
     *  its rendered recovery is that site's, through the sheet. */
    @Test fun quickDoseSheetRetriesThroughTheChecklistSender() {
        val site = formCase(
            source("MainViewModel", "doseLogFor", "logSupplementIntake"), "clinical", "supplements/supp-1/log", queueAck,
            fixture = { regimenReads(); PendingAdd.target = "dose" }, host = { RegimenHost() },
            fill = { tap("Fictional medicine"); text("Dose", "8 mg") },
            save = { tap("Log dose"); compose.mainClock.advanceTimeBy(6000) },
            // Held: the regimen stays guarded, so a second tick cannot file the dose twice.
            locked = { compose.onNodeWithContentDescription("Log dose · Fictional medicine").assertIsNotEnabled() })
        site.mount(); site.fill(); site.lossAfterCommit(); site.submit()
        Assert.assertEquals(1, site.savedCount()); site.assertFieldsLocked()
        // The held dose's recovery line shows in the sheet and on the regimen behind it — one attempt.
        Assert.assertTrue(compose.onAllNodes(hasText("Retry", substring = false) and isEnabled()).fetchSemanticsNodes().isNotEmpty())
        site.changeLiveContext(); site.retry()
        val sent = site.wire()
        Assert.assertEquals(2, sent.size)
        Assert.assertEquals("the sheet's frozen body and key", sent[0], sent[1])
        Assert.assertTrue(sent[0].body, sent[0].body.contains("\"dose\":\"8 mg\""))
        Assert.assertEquals(1, site.savedCount())
    }
    @Test fun retry_MeasurementsScreen_MeasurementsContent_createAnnotation_1() = recover(source("MeasurementsScreen", "MeasurementsContent", "createAnnotation", 1))
    @Test fun retry_MedicalHistoryScreen_MedicalHistoryContent_createRecord_1() = recover(source("MedicalHistoryScreen", "MedicalHistoryContent", "createRecord", 1))
    @Test fun retry_NewbornScreen_quickLog_logNewborn_1() = recover(source("NewbornScreen", "quickLog", "logNewborn", 1))
    @Test fun retry_NotificationsScreen_SupplementTakeDialog_logTaken_1() = recover(source("NotificationsScreen", "SupplementTakeDialog", "logTaken", 1))
    @Test fun retry_NutritionScreen_AddFoodDialog_createFood_1() = recover(source("NutritionScreen", "AddFoodDialog", "createFood", 1))
    @Test fun retry_NutritionScreen_AddFoodDialog_logFood_1() = recover(source("NutritionScreen", "AddFoodDialog", "logFood", 1))
    @Test fun retry_NutritionScreen_AddFoodDialog_logFood_2() = recover(source("NutritionScreen", "AddFoodDialog", "logFood", 2))
    @Test fun retry_NutritionScreen_AddFoodDialog_logFood_3() = recover(source("NutritionScreen", "AddFoodDialog", "logFood", 3))
    @Test fun retry_NutritionScreen_NutritionContent_createMealPreset_1() = recover(source("NutritionScreen", "NutritionContent", "createMealPreset", 1))
    @Test fun retry_NutritionScreen_NutritionContent_logMealPreset_1() = recover(source("NutritionScreen", "NutritionContent", "logMealPreset", 1))
    @Test fun retry_NutritionScreen_NutritionContent_logMeasurement_1() = recover(source("NutritionScreen", "NutritionContent", "logMeasurement", 1))
    @Test fun retry_onboarding_MedicationStep_MedicationStep_addSupplement_1() = recover(source("onboarding/MedicationStep", "MedicationStep", "addSupplement", 1))
    @Test fun retry_onboarding_LabStep_LabStep_createLabPanel_1() = recover(source("onboarding/LabStep", "LabStep", "createLabPanel", 1))
    @Test fun retry_onboarding_RelativesStep_RelativesStep_createMember_1() = recover(source("onboarding/RelativesStep", "RelativesStep", "createMember", 1))
    @Test fun retry_onboarding_InviteStep_InviteStep_inviteMember_1() = recover(source("onboarding/InviteStep", "InviteStep", "inviteMember", 1))
    @Test fun retry_OnboardingScreens_OnboardMeasurementForm_logMeasurement_1() = recover(source("OnboardingScreens", "OnboardMeasurementForm", "logMeasurement", 1))
    @Test fun retry_OnboardingScreens_OnboardMemberForm_createMember_1() = recover(source("OnboardingScreens", "OnboardMemberForm", "createMember", 1))
    @Test fun retry_OnboardingScreens_OnboardRecordForm_createRecord_1() = recover(source("OnboardingScreens", "OnboardRecordForm", "createRecord", 1))
    @Test fun retry_OnboardingScreens_doUpload_uploadDocument_1() = recover(source("OnboardingScreens", "doUpload", "uploadDocument", 1))
    @Test fun retry_ParseDocumentScreen_saveReadings_logMeasurement_1() = recover(source("ParseDocumentScreen", "saveReadings", "logMeasurement", 1))
    @Test fun retry_PersistedAssessmentDialog_PersistedAssessmentDialog_createAssessment_1() = recover(source("PersistedAssessmentDialog", "PersistedAssessmentDialog", "createAssessment", 1))
    @Test fun retry_PersistedLabPanelDialog_PersistedLabPanelDialog_createLabPanel_1() = recover(source("PersistedLabPanelDialog", "PersistedLabPanelDialog", "createLabPanel", 1))
    @Test fun retry_PersonScreen_DosesSection_logDose_1() = recover(source("PersonScreen", "DosesSection", "logDose", 1))
    @Test fun retry_PersonScreen_GiveLoginAccessDialog_inviteMember_1() = recover(source("PersonScreen", "GiveLoginAccessDialog", "inviteMember", 1))
    @Test fun retry_PersonScreen_PersonHealthSections_createRecord_1() = recover(source("PersonScreen", "PersonHealthSections", "createRecord", 1))
    @Test fun retry_PersonScreen_PersonHealthSections_createRecord_2() = recover(source("PersonScreen", "PersonHealthSections", "createRecord", 2))
    @Test fun retry_PersonScreen_PersonScreen_createRelationship_1() = recover(source("PersonScreen", "PersonScreen", "createRelationship", 1))
    @Test fun retry_PregnancyScreen_PregnancyContent_createPregnancy_1() = recover(source("PregnancyScreen", "PregnancyContent", "createPregnancy", 1))
    @Test fun retry_PregnancyScreen_PregnancyContent_logPregnancyEvent_1() = recover(source("PregnancyScreen", "PregnancyContent", "logPregnancyEvent", 1))
    @Test fun retry_PregnancyScreen_PregnancyContent_logPregnancyEvent_2() = recover(source("PregnancyScreen", "PregnancyContent", "logPregnancyEvent", 2))
    /** A review save is a QUEUE capture (`replaceReviewed` -> `logPregnancyEvent`), unlike the direct sends the generic
     *  `recover` harness drives: a lost answer cannot lock the dialog UNKNOWN. The capture is durable the moment the
     *  dialog closes, the refused original is replaced, and the queue replays the SAME key — so pin that. */
    @Test fun retry_PregnancyScreen_ReviewPregnancySession_logPregnancyEvent_1() {
        val site = cases().single { it.id == source("PregnancyScreen", "ReviewPregnancySession", "logPregnancyEvent", 1) }
        site.mount(); site.fill()
        val refusedKey = kotlinx.coroutines.runBlocking { repo.offlineQueue()!!.snapshot() }.single { it.failureStatus == 422 }.idempotencyKey
        site.lossAfterCommit(); site.submitRaw()
        waitOrShow("the replacement's single send") { pumpMainLooper(); site.wire().size == 1 }
        waitOrShow("the review dialog to close on the durable capture") { pumpMainLooper(); absent("Save session") }
        val queued = kotlinx.coroutines.runBlocking { repo.offlineQueue()!!.projectionSnapshot() }
        Assert.assertEquals("the replacement is the one entry, under the key that was sent", listOf(site.wire().single().key), queued.map { it.idempotencyKey })
        Assert.assertNotEquals("the refused original is replaced, not resent", refusedKey, queued.single().idempotencyKey)
        Assert.assertEquals(1, site.savedCount())
    }
    @Test fun retry_ReportsScreen_ReportsContent_createReportTemplate_1() = recover(source("ReportsScreen", "ReportsContent", "createReportTemplate", 1))
    @Test fun retry_ReportsScreen_create_createReportSchedule_1() = recover(source("ReportsScreen", "create", "createReportSchedule", 1))
    @Test fun retry_RouteImportState_retry_importWorkoutRoute_1() = recover(source("RouteImportState", "retry", "importWorkoutRoute", 1))
    @Test fun retry_ScreeningScreen_ScreeningScreen_createEvent_1() = recover(source("ScreeningScreen", "ScreeningScreen", "createEvent", 1))
    @Test fun retry_Screens_log_logIntimacy_1() = recover(source("Screens", "log", "logIntimacy", 1))
    @Test fun retry_SleepScreen_ScopedSleepScreen_createEvent_1() = recover(source("SleepScreen", "ScopedSleepScreen", "createEvent", 1))
    @Test fun retry_SleepScreen_ScopedSleepScreen_logSleep_1() = recover(source("SleepScreen", "ScopedSleepScreen", "logSleep", 1))
    @Test fun retry_SupplementsScreen_AddSupplementDialog_addSupplement_1() = recover(source("SupplementsScreen", "AddSupplementDialog", "addSupplement", 1))
    @Test fun retry_SupplementsScreen_AddSupplementDialog_createSupplementCatalog_1() = recover(source("SupplementsScreen", "AddSupplementDialog", "createSupplementCatalog", 1))
    @Test fun retry_SupplementsScreen_MedChangeCard_logEpisode_1() = recover(source("SupplementsScreen", "MedChangeCard", "logEpisode", 1))
    @Test fun retry_SupplementsScreen_RegimenContent_logSupplementIntake_1() = recover(source("SupplementsScreen", "RegimenContent", "logSupplementIntake", 1))
    @Test fun retry_SupplyPanel_StockDialog_recordSupplyStock_1() = recover(source("SupplyPanel", "StockDialog", "recordSupplyStock", 1))
    @Test fun retry_TravelScreen_TravelScreen_addSupplement_1() = recover(source("TravelScreen", "TravelScreen", "addSupplement", 1))
    @Test fun retry_TravelScreen_TravelScreen_createImmunization_1() = recover(source("TravelScreen", "TravelScreen", "createImmunization", 1))
    @Test fun retry_TreatmentScreen_TreatmentContent_createTreatmentCycle_1() = recover(source("TreatmentScreen", "TreatmentContent", "createTreatmentCycle", 1))
    @Test fun retry_TreeScreen_TreeContent_createMember_1() = recover(source("TreeScreen", "TreeContent", "createMember", 1))
    @Test fun retry_FamilyHistoryCapture_FamilyHistoryCapture_createMember_1() = recover(source("FamilyHistoryCapture", "FamilyHistoryCapture", "createMember", 1))
    @Test fun retry_FamilyHistoryCapture_FamilyHistoryCapture_createRecord_1() = recover(source("FamilyHistoryCapture", "FamilyHistoryCapture", "createRecord", 1))
    @Test fun retry_UsersScreen_UsersScreen_inviteMember_1() = recover(source("UsersScreen", "UsersScreen", "inviteMember", 1))
    @Test fun retry_VoiceAssistant_confirm_voiceIntentApplyBatch_1() = recover(source("VoiceAssistant", "confirm", "voiceIntentApplyBatch", 1))

    /** This manifest edge calls replaceRoutine after its create was acknowledged. Its cleanup replays the
     * keyed create (same bytes, same key: the server answers with the existing copy) and then deletes the
     * original, so treating it as a second create fixture would be false coverage.
     * Keep the unconditional registry mismatch until the inventory classifies that edge correctly. */
    @Test fun routineCleanupAfterAcknowledgedCreateDoesNotCreateAgain() {
        exerciseReads()
        api.onMethod("$base/workout-routines", "POST", gson.toJson(routine.copy(id = "saved-1")), 201)
            .onMethod("$base/workout-routines/routine-1", "DELETE", """{"detail":"Cleanup unavailable"}""", 503)
        compose.renderScreen {
            // The host (ExerciseScreen routine edit) seeds the editor from the routine: Update needs an exercise to save.
            WorkoutEditorDialog(repo, FAMILY_ID, "mem-1", day.toString(), null, emptyList(),
                prefill = listOf(WorkoutExerciseDto(name = "Squat", sets = listOf(WorkoutSetDto(weight = 50.0, reps = 8)))),
                prefillTitle = routine.name, routineEdit = routine,
                onDismiss = {}, onSaved = { completed++ })
        }
        text("Workout name", "Fictional replacement")
        tap("Update routine"); compose.awaitText("Replacement saved; original remains")
        val first = api.requestBodies.filter { it.first == "POST" && it.second == "$base/workout-routines" }
        Assert.assertEquals(1, first.size)
        api.onMethod("$base/workout-routines/routine-1", "DELETE", "", 204)
        tap("Retry cleanup")
        compose.waitUntilShowing(20_000) { api.requests.count { it == "DELETE $base/workout-routines/routine-1" } == 2 }
        // Retry cleanup replays the keyed create (the server answers with the same copy): the same bytes under
        // ONE key, so a replacement can never be created twice (as ExerciseReplacementImportRetryTest pins).
        Assert.assertEquals(first + first, api.requestBodies.filter { it.first == "POST" && it.second == "$base/workout-routines" })
        api.assertOneCreateKey("$base/workout-routines", sends = 2)
        api.assertNoUnmatchedRequests()
    }

    @Test fun registryCoversEveryListedSender() {
        val manifest = generateSequence(java.io.File(".").absoluteFile) { it.parentFile }
            .map { java.io.File(it, "web/src/lib/formWriteSites.json") }.first { it.isFile }
        val document = com.google.gson.JsonParser.parseString(manifest.readText()).asJsonObject
        // A sender's rendered case has the sender's own ID, unless the list names another.
        val expected = document["senders"].asJsonObject.entrySet().filter { it.key.startsWith("android:") }
            .map { (id, sender) -> sender.asJsonObject["case"]?.asString ?: id }.toSet()
        val composed = document["composedCases"].asJsonArray.map { it.asString }.toSet()
        Assert.assertEquals(composed, composedHosts().map { it.id }.toSet())
        val ids = cases().map { it.id }
        Assert.assertEquals(ids.size, ids.toSet().size)
        Assert.assertEquals("Every listed sender needs a rendered retry case", expected, ids.toSet())
    }

    private fun insuranceReads() {
        api.on("$base/insurance-policies", "[]").on("$base/insurance-claims", "[]").on("$base/medical-expenses", "[]")
    }
    private fun assessmentReads() {
        val definition = QuestionnaireDefOut("phq9", "Fictional questionnaire", "PHQ-9", "mental_health", "Symptoms", "Choose one answer.",
            disclaimer = "Fictional screening aid", citation = "Fixture", max_score = 3,
            bands = listOf(QuestionnaireBandOut(0, 3, "Example band", "none")),
            questions = listOf(QuestionnaireQuestionOut("q9", "Fictional question", listOf(QuestionnaireOptionOut("Selected answer", 3)))))
        api.on("$base/questionnaire-catalog", gson.toJson(QuestionnaireCatalogOut(listOf(definition),
            CrisisResourcesOut("GB", emptyList(), "https://example.test/help", "Fictional emergency guidance."))))
        api.on("$base/assessments", "[]").on("$base/events", "[]")
    }
    private fun reportReads() {
        api.on("$base/report-templates", "[]").on("$base/report-schedules", "[]")
            .on("$base/members/mem-1/report", """{"member_name":"Fictional person","generated_at":"2026-10-16","expires_at":"2026-10-17","sections":["profile"]}""")
        viewModel()
    }
    private fun clinicalCases() = listOf(
        formCase(source("CareTeamScreen", "CareTeamContent", "createCareProvider"), "clinical", "care-providers",
            """{"id":"saved-1","name":"Fictional café clinic","record_ids":[]}""",
            fixture = { api.on("$base/care-providers", "[]") }, host = { CareTeamScreen(repo, session) },
            fill = { tap("Add provider"); text("Name", "Fictional café clinic") }, save = { tap("Add provider") },
            locked = { locked("Name", "Fictional café clinic") }),
        formCase(source("GeneticsScreen", "GeneticsPersonReadContent", "createGeneticVariant"), "clinical", "genetic-variants",
            """{"id":"saved-1","member_id":"mem-1","gene":"BRCA1","exclude_from_processing":false}""",
            fixture = { api.on("$base/genetic-variants", "[]") }, host = { GeneticsScreen(repo, session) },
            fill = { tap("Add variant"); text("Gene", "BRCA1") }, save = { tap("Add variant") }, locked = { locked("Gene", "BRCA1") }),
        formCase(source("TreatmentScreen", "TreatmentContent", "createTreatmentCycle"), "clinical", "treatment-cycles",
            """{"id":"saved-1","member_id":"mem-1","regimen":"Fictional regimen","started_on":"2026-10-16","cycle_length_days":21,"status":"active"}""",
            fixture = { api.on("$base/treatment-cycles", "[]") }, host = { TreatmentScreen(repo, session, day) },
            fill = { tap("Add treatment"); text("Regimen", "Fictional regimen") }, save = { tap("Add treatment") },
            locked = { locked("Regimen", "Fictional regimen") }),
        formCase(source("InsuranceScreen", "InsuranceScreen", "createInsurancePolicy"), "clinical", "insurance-policies",
            """{"id":"saved-1","insurer":"Fictional insurer"}""", fixture = { insuranceReads() }, host = { InsuranceScreen(repo, session) },
            fill = { tap("Add policy"); text("Insurer", "Fictional insurer") }, save = { tap("Add policy") }, locked = { locked("Insurer", "Fictional insurer") }),
        formCase(source("InsuranceScreen", "ClaimsTab", "createInsuranceClaim"), "clinical", "insurance-claims",
            """{"id":"saved-1","provider":"Fictional clinic","status":"submitted"}""", fixture = { insuranceReads() }, host = { InsuranceScreen(repo, session) },
            fill = { tap("▸  Manage claims"); tap("Add claim"); text("Provider (who billed)", "Fictional clinic") },
            save = { tap("Add claim") }, locked = { locked("Provider (who billed)", "Fictional clinic") }),
        formCase(source("InsuranceScreen", "ExpensesTab", "createMedicalExpense"), "clinical", "medical-expenses",
            """{"id":"saved-1","expense_date":"2026-10-16","category":"copay","amount":42.5,"reimbursable":false}""",
            fixture = { insuranceReads() }, host = { InsuranceScreen(repo, session) },
            fill = { tap("▸  Expenses & spending"); tap("Add expense"); text("Amount", "42.5") },
            save = { tap("Add expense") }, locked = { locked("Amount", "42.5") }),
        renewalCase("addRenewalReminder", "createEvent"),
        renewalCase("PoliciesTab", "addRenewalReminder"),
        formCase(source("PersistedLabPanelDialog", "PersistedLabPanelDialog", "createLabPanel"), "clinical", "lab-panels", labPanelReply,
            fixture = { api.on("$base/lab-panels", "[]").on("$base/lab-catalog", """{"analytes":[],"panels":[]}""") },
            host = { LabsScreen(repo, session, preselectMemberId = "mem-1") },
            fill = { tap("Add lab panel"); text("Analyte name", "Fictional marker"); text("Value", "6.8") },
            save = { tap("Save results") }, locked = { locked("Analyte name", "Fictional marker"); locked("Value", "6.8") }),
        formCase(source("PersistedAssessmentDialog", "PersistedAssessmentDialog", "createAssessment"), "clinical", "assessments", assessmentReply,
            fixture = { assessmentReads() }, host = { AssessmentsScreen(repo, session, initialTakeKey = "phq9", todayDate = day) },
            fill = { tap("Selected answer") }, save = { tap("Save") }, locked = { compose.onNodeWithText("Selected answer").assertIsSelected().assertIsNotEnabled() }),
        formCase(source("AssessmentsScreen", "ScopedAssessmentsScreen", "createEvent"), "clinical", "events", event,
            fixture = { assessmentReads() }, host = { AssessmentsScreen(repo, session, todayDate = day) },
            fill = { tap("Reminders"); tap("Fictional questionnaire") }, save = { tap("Every 3 months") }, locked = { actionLocked("Every month") }),
        formCase(source("AssessmentsScreen", "PersistedRetakeDialog", "createEvent"), "clinical", "events", event,
            fixture = { assessmentReads(); api.onMethod("$base/assessments", "POST", assessmentReply, 201) },
            host = { AssessmentsScreen(repo, session, initialTakeKey = "phq9", todayDate = day) },
            fill = { tap("Selected answer"); tap("Save"); compose.awaitText("Track PHQ-9 over time?") }, save = { tap("Every 3 months") },
            locked = { actionLocked("Every month"); Assert.assertEquals(1, api.requests.count { it == "POST $base/assessments" }) },
            afterReplay = { assertWriteCount("assessments", 1) }),
        formCase(source("HubsScreen", "NewHubDialog", "createHub"), "clinical", "members/mem-1/hubs",
            """{"id":"saved-1","member_id":"mem-1","title":"Fictional energy","default_window":{"preset":"90d"},"tiles":[]}""",
            fixture = { api.on("$base/hub-templates", "[]") },
            // hub_builder is an operator flag, off by default; the dialog fails closed without it.
            host = { NewHubDialog(repo, FAMILY_ID, "mem-1", onDismiss = {}, onCreated = { completed++ },
                session = session.copy(featureFlags = session.featureFlags + ("hub_builder" to true))) },
            fill = { text("Name", "Fictional energy") }, save = { tap("Create") }, locked = { locked("Name", "Fictional energy") }),
        formCase(source("ReportsScreen", "ReportsContent", "createReportTemplate"), "clinical", "report-templates",
            """{"id":"saved-1","member_id":"mem-1","name":"Fictional report","sections":["profile"],"created_at":"2026-10-16"}""",
            fixture = { reportReads() }, host = { ReportsScreen(vm, session) },
            fill = { tap("Custom report"); tap("Save as template"); text("Template name", "Fictional report") },
            save = { tap("Save") }, locked = { locked("Template name", "Fictional report") }),
        formCase(source("ReportsScreen", "create", "createReportSchedule"), "clinical", "report-schedules",
            """{"id":"saved-1","member_id":"mem-1","template_id":"template-1","template_name":"Fictional report","recipient_email":"reader@example.test","cadence":"monthly","active":true,"password_set":true,"next_run_at":"2026-11-16","created_at":"2026-10-16","password":null}""",
            fixture = { reportReads(); api.on("$base/report-templates", """[{"id":"template-1","member_id":"mem-1","name":"Fictional report","sections":["profile"],"created_at":"2026-10-16","selection_policy_version":"doctor-v1"}]""")
                // The schedule's canonical RecipientEmailField reads saved care-team contacts.
                api.on("$base/care-providers", "[]") },
            host = { ReportsScreen(vm, session) }, fill = { tap("Custom report"); tap("Schedule"); text("Recipient email", "reader@example.test") },
            save = { tap("Schedule") }, locked = { locked("Recipient email", "reader@example.test") }),
        immunizationCase("markGiven", "createImmunization", true),
        immunizationCase("ImmunizationsScreen", "markGiven", true),
        immunizationCase("ImmunizationsScreen", "createImmunization", false),
        travelCase(false), travelCase(true),
    )
    private fun renewalCase(declaration: String, call: String) = formCase(source("InsuranceScreen", declaration, call), "clinical", "events", event,
        fixture = { insuranceReads(); api.on("$base/insurance-policies", """[{"id":"policy-1","member_id":"mem-1","insurer":"Fictional insurer","renewal_date":"2027-03-01"}]""") },
        host = { InsuranceScreen(repo, session) }, fill = { tap("▸  Manage policies") },
        save = { description("Add a renewal reminder for Fictional insurer") },
        locked = { compose.onNodeWithContentDescription("Add a renewal reminder for Fictional insurer").assertIsNotEnabled() })
    private fun immunizationCase(declaration: String, call: String, mark: Boolean) = formCase(source("ImmunizationsScreen", declaration, call),
        "clinical", "immunizations", """{"id":"saved-1","member_id":"mem-1","vaccine_code":"hepb","dose_number":1,"given_on":"2026-10-16"}""",
        fixture = { api.on("$base/immunizations", "[]"); api.on("$base/members", """[{"id":"mem-1","display_name":"Fictional person","is_self":true,"birth_date":"2019-01-01"}]""") },
        host = { ImmunizationsScreen(repo, session, "mem-1", day, readClock = { clock }) },
        fill = {
            tap("Schedule details & record a dose")
            if (mark) {
                compose.onNode(hasScrollToIndexAction()).performScrollToNode(markGiven)
            } else text("Provider (optional)", "Fictional clinic")
        }, save = {
            if (mark) {
                markGivenShown = compose.onAllNodes(markGiven).fetchSemanticsNodes().size
                compose.onAllNodes(markGiven).onFirst().performClick()
                compose.onNode(hasText("Record dose") and hasAnyAncestor(isDialog())).performClick()
            } else tap("Record dose")
        }, locked = {
            // A locked dose row drops its action (ScheduleRow onMark = null); the others keep theirs.
            if (mark) Assert.assertTrue(compose.onAllNodes(markGiven).fetchSemanticsNodes().size < markGivenShown)
            else locked("Provider (optional)", "Fictional clinic")
        })
    private val markGiven = hasContentDescription("as given", substring = true)
    private var markGivenShown = 0
    private fun travelCase(medication: Boolean) = formCase(source("TravelScreen", "TravelScreen", if (medication) "addSupplement" else "createImmunization"),
        "clinical", if (medication) "supplements" else "immunizations",
        if (medication) """{"id":"saved-1","member_id":"mem-1","kind":"medication","active":true,"name":"Fictional prophylaxis","frequency":"daily","target_per_day":1}"""
        else """{"id":"saved-1","member_id":"mem-1","vaccine_code":"yf","given_on":"2026-10-16"}""",
        fixture = { api.on("$base/immunizations", "[]").on("$base/travel-catalog", """{"disclaimer":"Fictional travel guidance.","destinations":[{"key":"ke","name":"Kenya","region":"Africa","vaccines":[{"code":"yf","name":"Yellow fever","requirement":"required","note":"Fictional note"}],"medications":[{"name":"Fictional prophylaxis","category":"malaria","note":"Fictional note"}],"advice":[]}]}""") },
        host = { TravelScreen(repo, session, preselectMemberId = "mem-1") }, fill = { compose.awaitText("Yellow fever") },
        save = { tap(if (medication) "Add" else "Record") }, locked = { actionLocked(if (medication) "Add" else "Record") })

    private fun sleepReads() { api.on("$base/sleep-entries", "[]").on("$base/events", "[]") }
    private fun cycleReads() {
        api.on("$base/cycle-logs", "[]").on("$base/events", "[]").on("$base/pregnancies", "[]")
            .on("$base/cycle-preference", """{"member_id":"mem-1","expected_cycle_length":28,"expected_period_length":5,"suppresses_ovulation":false}""")
        viewModel()
    }
    private fun nutritionReads() {
        api.on("$base/food-entries", "[]").on("$base/meal-presets", "[]")
            .on("$base/nutrition-goal", """{"member_id":"mem-1","calorie_target":2000,"water_target_ml":2000,"nutrient_targets":{}}""")
            .on("$base/food-catalog", """[{"id":"food-1","name":"Fictional porridge","serving_qty":40,"serving_unit":"g","calories":150,"protein_g":5,"carbs_g":27,"fat_g":3}]""")
            .on("$base/food-estimate/status", """{"text":false,"photo":false}""")
            .on("$base/supplements", "[]")
        viewModel()
    }
    private fun hubReads() {
        // A screening applies only to a person of known age (screeningPlan's screeningAge).
        api.on("$base/members/mem-1", gson.toJson(MemberDto("mem-1", "Fictional person", is_self = true, user_id = "user-1", birth_year = 1980)))
        api.on("$base/records", """[{"id":"rec-pots","member_id":"mem-1","record_type":"condition","occurred_on":"2023-05-01","title":"Postural orthostatic tachycardia (POTS)"}]""")
            .on("$base/stand-tests", "[]").on("$base/daily-checkins", "[]").on("$base/episodes", "[]")
            .on("$base/supplements", "[]").on("$base/documents", "[]").on("$base/events", "[]")
            .on("$base/condition-pack-catalog", """{"packs":[{"key":"pots","label":"POTS","symptom_kinds":["pots_flare"],"checkin_fields":[{"key":"stress","label":"Stress","kind":"scale"}],"features":[],"lag_days":[1],"min_attacks":8,"analysis_mode":"case_crossover","disclaimer":"Fictional associations."}]}""")
            .on("$base/members/mem-1/trigger-analysis", """{"pack":"pots","status":"locked","attacks_logged":0,"attacks_needed":8,"window_days":180,"findings":[]}""")
            .on("$base/members/mem-1/orthostatic-summary", """{"count":0,"threshold":30,"trend":[]}""")
    }
    private fun date(label: String, digits: String) {
        compose.awaitText(label)
        val node = compose.onNodeWithContentDescription("$label picker")
        if (hasAnyAncestor(hasScrollAction()).matches(node.fetchSemanticsNode())) node.performScrollTo()
        node.performTouchInput { click() }
        description("Switch to text input mode")
        // The picker's own field: the form behind it may itself be a dialog with text fields.
        compose.onNode(hasSetTextAction() and hasAnyAncestor(isDialog()) and hasText("Date", substring = false)).performTextReplacement(digits)
        tap("OK")
    }
    private fun trackingCases() = listOf(
        formCase(source("EpisodesScreen", "EpisodesScreen", "logEpisode"), "tracking", "episodes", queueAck,
            fixture = { sleepReads(); api.on("$base/episodes", "[]") },
            host = { EpisodesScreen(repo, session, "mem-1", day) },
            // Save needs "ongoing" or a duration (EpisodesScreen AddEpisodeDialog `valid`).
            fill = { tap("Log episode"); text("How long (hours)", "2"); text("Notes (optional)", "Fictional café 🌱") }, save = { tap("Save") },
            locked = { locked("Notes (optional)", "Fictional café 🌱") }),
        formCase(source("JournalScreen", "save", "saveJournalEntry"), "tracking", "journal-entries", queueAck,
            // "mem-1" is the signed-in person's own private diary: its prose is sealed with the
            // session's diary key before it is sent, so the fixture holds one.
            fixture = {
                com.dossiermd.security.VaultCustody.storeJournalKey("user-1", ByteArray(32) { 9 })
                api.on("$base/journal-entries", "[]").on("$base/sleep-entries", "[]")
            },
            host = { JournalScreen(repo, session, "mem-1", day) },
            fill = { text("How was your day?", "Fictional café 🌱"); tap("😄 Great") },
            // Save waits for the day's own entry to be READ (a whole-day PUT replaces it): tap it once enabled.
            save = { awaitNode(hasText("Save today's entry") and hasClickAction() and isEnabled()); tap("Save today's entry") },
            locked = { locked("How was your day?", "Fictional café 🌱") }, method = "PUT", status = 200),
        formCase(source("SleepScreen", "ScopedSleepScreen", "logSleep"), "tracking", "sleep-entries", queueAck,
            fixture = { sleepReads() }, host = { SleepScreen(repo, session, "mem-1", openLogger = true) },
            fill = { tap("Just how long"); text("Hours", "8"); text("Journal", "Fictional café 🌱") }, save = { tap("Save") },
            locked = { locked("Hours", "8"); locked("Journal", "Fictional café 🌱") }),
        formCase(source("SleepScreen", "ScopedSleepScreen", "createEvent"), "tracking", "events", event,
            fixture = { sleepReads() }, host = { SleepScreen(repo, session, "mem-1") },
            fill = { tap("Reminders"); compose.awaitText("Remind me to log sleep") }, save = { tap("Set reminder") },
            locked = { actionLocked("Every day") }),
        formCase(source("NewbornScreen", "quickLog", "logNewborn"), "tracking", "newborn-logs", queueAck,
            fixture = { api.on("$base/newborn-logs", "[]") }, host = { NewbornScreen(repo, session, nowMillis = { clock }) },
            fill = { tap("Feed"); tap("Bottle"); text("Volume (ml)", "120") }, save = { tap("Log") }, locked = { locked("Volume (ml)", "120") }),
        formCase(source("CycleScreen", "CycleContent", "logCycleDay"), "tracking", "cycle-logs", queueAck,
            fixture = { cycleReads() }, host = { CycleScreen(vm, session, currentDay = day.toString()) },
            fill = { tap("Symptoms"); text("Notes", "Fictional café 🌱") }, save = { tap("Save day") }, locked = { locked("Notes", "Fictional café 🌱") }),
        formCase(source("CycleScreen", "CycleContent", "createEvent"), "tracking", "events", event,
            fixture = { cycleReads() }, host = { CycleScreen(vm, session, currentDay = day.toString()) },
            fill = { tap("Cycle tools") }, save = { tap("Remind me daily") }, locked = { actionLocked("Remind me daily") }),
        formCase(source("Screens", "log", "logIntimacy"), "tracking", "intimacy-log", queueAck,
            fixture = { api.on("$base/intimacy-logs", "[]") }, host = { IntimacyDialog(repo, FAMILY_ID, "mem-1", onDismiss = { completed++ }, memberName = "Fictional person") },
            fill = { compose.awaitText("Protected") }, save = { tap("Protected") }, locked = { actionLocked("Unprotected") }),
        formCase(source("AssessmentsScreen", "MoodCheckinCard", "logMeasurement"), "tracking", "measurements", queueAck,
            fixture = { assessmentReads() }, host = { AssessmentsScreen(repo, session, todayDate = day) },
            // "Rate Mood" is disabled until today's readings land ("not yet" replaces "loading…").
            fill = { compose.awaitText("Mood · not yet"); tap("Rate Mood") }, save = { tap("7") }, locked = { actionLocked("6") }),
        formCase(source("HubPanels", "StandTestPanel", "logStandTest"), "tracking", "stand-tests", queueAck,
            fixture = { hubReads() }, host = { HubTestPanels(repo, session, "rec-pots", captureInstant = { java.time.Instant.ofEpochMilli(clock).toString() }) },
            fill = { tap("Log a test"); text("Resting (lying) heart rate", "64"); text("1 min", "104") },
            save = { tap("Save test") }, locked = { locked("Resting (lying) heart rate", "64"); locked("1 min", "104") }),
        formCase(source("HubPanels", "TriggersPanel", "logEpisode"), "tracking", "episodes", queueAck,
            fixture = { hubReads() }, host = { HubTestPanels(repo, session, "rec-pots", captureInstant = { java.time.Instant.ofEpochMilli(clock).toString() }) },
            fill = { compose.awaitText("Log pots flare") }, save = { tap("Log pots flare") }, locked = { actionLocked("Log pots flare") }),
        formCase(source("HubPanels", "TriggersPanel", "logCheckin"), "tracking", "daily-checkins", queueAck,
            fixture = { hubReads() }, host = { HubTestPanels(repo, session, "rec-pots", captureInstant = { java.time.Instant.ofEpochMilli(clock).toString() }) },
            fill = { tap("Check in"); tap("3") }, save = { tap("Save check-in") }, locked = { compose.onNodeWithText("3").assertIsSelected().assertIsNotEnabled() }),
        formCase(source("HubPanels", "TriggersPanel", "createEvent"), "tracking", "events", event,
            fixture = { hubReads() }, host = { HubTestPanels(repo, session, "rec-pots") },
            fill = { compose.awaitText("Remind me to check in daily") },
            save = { compose.onNode(isToggleable() and hasAnySibling(hasText("Remind me to check in daily"))).performScrollTo().performClick() },
            locked = { compose.onNode(isToggleable() and hasAnySibling(hasText("Remind me to check in daily"))).assertIsNotEnabled() }),
        formCase(source("HubPanels", "HubScreeningBody", "createEvent"), "tracking", "events", event,
            fixture = { hubReads() }, host = { HubTestPanels(repo, session, "rec-t2d") },
            fill = { compose.awaitText("Diabetic eye screening"); compose.onAllNodes(hasText("Schedule") and hasClickAction()).onFirst().performScrollTo().performClick(); date("Date", "01012099") },
            save = { tap("Schedule") }, locked = { compose.onNodeWithText(fmtDate("2099-01-01")).assertExists(); actionLocked("Schedule") }),
        formCase(source("PregnancyScreen", "PregnancyContent", "createPregnancy"), "tracking", "pregnancies",
            """{"id":"saved-1","member_id":"mem-1","due_date":"2027-01-01","started_on":"2026-10-16","active":true}""",
            fixture = { api.on("$base/pregnancies", "[]").on("$base/pregnancy-logs", "[]") },
            host = { PregnancyScreen(repo, session, "mem-1", currentDay = day.toString(), nowMillis = { clock }) },
            fill = { date("Estimated due date", "01012027"); text("Notes (optional)", "Fictional café 🌱") },
            save = { tap("Start tracking") }, locked = { locked("Notes (optional)", "Fictional café 🌱") }),
        pregnancyLogCase(true), pregnancyLogCase(false),
        formCase(source("NutritionScreen", "NutritionContent", "logMeasurement"), "tracking", "measurements", queueAck,
            fixture = { nutritionReads() }, host = { NutritionScreen(vm, session, currentDay = day.toString()) },
            fill = { compose.awaitText("250 ml") }, save = { tap("250 ml") }, locked = { actionLocked("250 ml") }),
        formCase(source("NutritionScreen", "NutritionContent", "logMealPreset"), "tracking", "meal-presets/preset-1/log", queueAck,
            fixture = { nutritionReads(); api.on("$base/meal-presets", """[{"id":"preset-1","name":"Fictional breakfast","meal":"breakfast","nutrients":{"calories":450}}]""") },
            host = { NutritionScreen(vm, session, currentDay = day.toString()) }, fill = { compose.awaitText("Fictional breakfast") },
            save = { tap("Log") }, locked = { actionLocked("Log") }),
        formCase(source("NutritionScreen", "NutritionContent", "createMealPreset"), "tracking", "meal-presets",
            """{"id":"saved-1","name":"Fictional breakfast","meal":"breakfast","nutrients":{"calories":450}}""",
            fixture = { nutritionReads() }, host = { NutritionScreen(vm, session, currentDay = day.toString()) },
            fill = { tap("New saved meal"); text("Name", "Fictional breakfast") }, save = { tap("Save") }, locked = { locked("Name", "Fictional breakfast") }),
        // Each pick path sends inline at its own launcher; there is no inner helper site.
        foodCase("AddFoodDialog", "logFood", 1, "catalog"),
        foodCase("AddFoodDialog", "logFood", 2, "custom"),
        foodCase("AddFoodDialog", "logFood", 3, "recent"),
        foodCase("AddFoodDialog", "createFood", 1, "catalogue_create"),
    )
    private fun pregnancyLogCase(kick: Boolean) = formCase(source("PregnancyScreen", "PregnancyContent", "logPregnancyEvent", if (kick) 1 else 2),
        "tracking", "pregnancy-logs", queueAck,
        fixture = { api.on("$base/pregnancies", """[{"id":"preg-1","member_id":"mem-1","last_period_date":"2026-03-12","started_on":"2026-03-12","active":true}]""").on("$base/pregnancy-logs", "[]") },
        host = { PregnancyScreen(repo, session, "mem-1", currentDay = day.toString(), nowMillis = { clock }) },
        fill = { tap(if (kick) "Start & count first kick" else "Start a contraction"); compose.runOnIdle { clock += 60_000 }; if (kick) tap("Record a kick") },
        save = { tap(if (kick) "Finish & save" else "Stop") },
        locked = { actionLocked(if (kick) "Record a kick" else "Stop") })
    private fun foodCase(declaration: String, call: String, occurrence: Int, mode: String) = formCase(
        source("NutritionScreen", declaration, call, occurrence), "tracking", if (mode == "catalogue_create") "food-catalog" else "food-entries",
        if (mode == "catalogue_create") """{"id":"saved-1","name":"Fictional toast","serving_qty":1,"serving_unit":"g","calories":320,"protein_g":0,"carbs_g":0,"fat_g":0}""" else queueAck,
        fixture = {
            nutritionReads()
            if (mode == "recent") api.on("$base/food-entries", """[{"id":"food-old","member_id":"mem-1","logged_on":"2026-10-15","meal":"breakfast","name":"Fictional recent food","quantity":1,"serving_unit":"serving","source":"manual","nutrients":{"calories":150}}]""")
            if (mode == "catalogue_create") api.onMethod("$base/food-entries", "POST", queueAck, 201)
        }, host = { NutritionScreen(vm, session, currentDay = day.toString()) },
        fill = {
            description("Add to Breakfast")
            when (mode) {
                "catalog" -> { text("Search foods", "Fictional"); tap("Fictional porridge"); text("Amount", "2") }
                "recent" -> tap("Recents")
                else -> {
                    tap("Custom"); text("Food name", "Fictional toast"); text("Calories (kcal)", "320")
                    // The checkbox is labelled by the Text beside it (no content description).
                    if (mode == "catalogue_create") clickChosen(isToggleable() and hasAnySibling(hasText("Save to my foods for next time")), -1)
                }
            }
        }, save = { tap(if (mode == "recent") "Fictional recent food" else "Add to Breakfast") },
        locked = {
            when (mode) {
                "catalog" -> locked("Amount", "2")
                // A locked recents row drops its click (RowItem onClick = null), it is not "disabled".
                "recent" -> compose.onAllNodes(hasText("Fictional recent food", substring = false)).onLast().assertHasNoClickAction()
                else -> locked("Food name", "Fictional toast")
            }
        }, afterReplay = { if (mode == "catalogue_create") assertWriteCount("food-entries", 1) })

    private val createdMember = """{"id":"member-new","display_name":"Fictional relative","sex":"male","birth_date":"1980-01-01"}"""
    private val createdRelationship = """{"id":"saved-1","from_member_id":"member-new","to_member_id":"mem-1","relation_type":"parent","biological":true}"""
    private val invitation = """{"id":"saved-1","family_id":"fam-1","email":"reader@example.test","role":"member","status":"pending","created_at":"2026-10-16T12:00:00Z","expires_at":"2026-10-23T12:00:00Z","token":null}"""
    private fun personReads() {
        api.on("$base/events", "[]").on("$base/relationships", "[]").on("$base/lab-panels", "[]")
            .on("$base/sleep-entries", "[]").on("$base/pregnancies", "[]").on("$base/food-entries", "[]")
            .on("$base/workout-sessions", "[]").on("$base/supplements", "[]").on("$base/doses", "[]")
            .on("$base/cycle-preference", """{"member_id":"mem-1","expected_cycle_length":28,"expected_period_length":5}""")
            .on("$base/nutrition-goal", """{"member_id":"mem-1","nutrient_targets":{}}""")
            .on("$base/workout-goal", """{"member_id":"mem-1"}""")
            .on("$base/members/mem-1/hubs", "[]").on("$base/genetic-variants", "[]").on("$base/treatment-cycles", "[]")
            .on("$base/members/mem-1/hereditary-risk", "[]").on("$base/intake-submissions", "[]")
            .on("$base/members/mem-1/social-history", """{"member_id":"mem-1"}""")
            .on("$base/members/mem-1/weight-goal", """{"member_id":"mem-1"}""")
            .on("$base/cycle-logs", "[]")
        assessmentReads()
        viewModel()
    }
    private fun treeReads() {
        api.on("$base/tree", """{"root_member_id":"mem-1","nodes":[],"edges":[]}""")
            .on("$base/tree/connected", """{"nodes":[],"edges":[],"units":[]}""")
            .on("$base/family-history", """{"entries":[]}""")
            .onMethod("$base/members", "POST", createdMember, 201)
        RuntimeEnvironment.getApplication().getSharedPreferences("dossiermd_ui", android.content.Context.MODE_PRIVATE)
            .edit().putBoolean("managed_person_ack", true).commit()
        viewModel()
    }
    private fun fillRelative() { tap("Add a person"); chooseRelationship("Father"); chooseAnchor(); text("Full name", "Fictional relative"); date("Date of birth", "01011980") }
    // The tree passes no anchor: "Of" starts empty and is chosen deliberately.
    private fun chooseAnchor() {
        awaitNode(hasContentDescription("Of picker")); compose.onNodeWithContentDescription("Of picker").performTouchInput { click() }
        compose.onAllNodesWithText("Fictional person").onLast().performClick()
    }
    /** Family history's "Add a relative" stays disabled until the members read lands, and a tap on a
     *  disabled button is silently dropped: wait for it to be enabled first. */
    private fun openHistoryCapture() {
        awaitNode(hasClickAction() and hasText(FamilyHistoryCopy.ADD_RELATIVE, substring = false) and isEnabled())
        tap(FamilyHistoryCopy.ADD_RELATIVE)
    }
    // The relationship starts unselected; the person form's one picker chooses it.
    private fun chooseRelationship(label: String) {
        awaitNode(hasContentDescription("Relation picker")); compose.onNodeWithContentDescription("Relation picker").performTouchInput { click() }
        tap(label)
    }
    private val onboardingSelf = MemberDto("mem-1", "Fictional person", is_self = true, user_id = "user-1", sex = "female", birth_year = 1985)
    private fun onboardingSession() = session.copy(me = session.me.copy(disclaimer_acknowledged_at = moment, unit_system = "metric"))
    // A finished step reads "Next" (onboardingSelf's profile is complete), an open one "Skip step".
    private fun skipOnboardingTo(step: String) = repeat(listOf("profile", "member", "record", "measurement", "document").indexOf(step)) {
        val advance = (hasText("Next", substring = false) or hasText("Skip step", substring = false)) and hasClickAction()
        awaitNode(advance); clickChosen(advance, -1)
    }
    @Composable private fun OnboardingHost(step: String) {
        androidx.compose.runtime.LaunchedEffect(Unit) { WelcomeWizard.forceOpen = true }
        androidx.compose.material3.TextButton(onClick = { WelcomeWizard.forceOpen = true }) { androidx.compose.material3.Text("Reopen setup") }
        GettingStartedCard(vm, onboardingSession(), forceOpen = WelcomeWizard.forceOpen,
            members = if (step == "member") listOf(onboardingSelf) else listOf(onboardingSelf, MemberDto("mem-2", "Fictional relative")),
            records = if (step in setOf("member", "record")) emptyList() else listOf(RecordOut("record-1", "mem-1", "condition", title = "Fictional condition")),
            measurements = emptyList(), documents = emptyList())
    }
    /** The goal gate's follow-up steps, mounted as the wizard hosts them: the real step over a
     *  FollowUpScope whose keyed write is the wizard's own (`rememberCreateFormWrite`, scope "onboard-<key>"). */
    @Composable private fun FollowUpHost(
        key: String, failureMessage: (Throwable, String) -> String = ::friendlyWriteError,
        step: @Composable (com.dossiermd.ui.onboarding.FollowUpScope) -> Unit,
    ) {
        val fid = session.activeFamilyId
        step(com.dossiermd.ui.onboarding.FollowUpScope(
            fid, "mem-1", { completed++ }, {}, {}, vm = vm, session = session, repo = repo,
            write = rememberCreateFormWrite(repo, fid, "onboard-$key", failureMessage = failureMessage),
            grantableRoles = listOf("viewer", "member", "admin"),
        ))
    }
    private fun onboardingStepCases() = listOf(
        formCase(source("onboarding/MedicationStep", "MedicationStep", "addSupplement"), "clinical", "supplements", supplementJson,
            fixture = { viewModel(); api.on("$base/supplement-catalog", "[]") },
            host = { FollowUpHost("medication") { com.dossiermd.ui.onboarding.MedicationStep(it) } },
            fill = { text("Medication", "Fictional medicine") }, save = { tap("Add medication") },
            locked = { locked("Medication", "Fictional medicine") }),
        formCase(source("onboarding/LabStep", "LabStep", "createLabPanel"), "clinical", "lab-panels", labPanelReply,
            fixture = { viewModel(); api.on("$base/lab-catalog", """{"analytes":[],"panels":[]}""") },
            host = { FollowUpHost("lab") { com.dossiermd.ui.onboarding.LabStep(it) } },
            fill = { text("Test name", "Fictional marker"); text("Result", "6.8") }, save = { tap("Save result") },
            locked = { locked("Test name", "Fictional marker"); locked("Result", "6.8") }),
        formCase(source("onboarding/RelativesStep", "RelativesStep", "createMember"), "people", "members", createdMember,
            fixture = { viewModel() },
            host = { FollowUpHost("relatives", { e, fallback -> relativesFailureMessage(e, fallback, billing = false) }) { com.dossiermd.ui.onboarding.RelativesStep(it) } },
            // Nothing is preselected; the relationship is a deliberate choice.
            fill = { text("Their name", "Fictional relative"); tap("Mother") }, save = { tap("Save") },
            locked = { locked("Their name", "Fictional relative") }),
        formCase(source("onboarding/InviteStep", "InviteStep", "inviteMember"), "people", "units/$FAMILY_ID/invitations", invitation,
            fixture = { viewModel() },
            host = { FollowUpHost("invite") { com.dossiermd.ui.onboarding.InviteStep(it) } },
            fill = { text("Email", "reader@example.test") }, save = { tap("Create invite") },
            locked = { locked("Email", "reader@example.test") }),
    )
    private fun peopleCases() = listOf(
        formCase(source("AllergiesScreen", "AllergiesPersonContent", "createRecord"), "people", "records",
            """{"id":"saved-1","member_id":"mem-1","record_type":"allergy","title":"Fictional pollen"}""",
            fixture = { }, host = { AllergiesScreen(repo, session, "mem-1") },
            fill = { tap("Add allergy or intolerance"); text("Title", "Fictional pollen") }, save = { tap("Save") }, locked = { locked("Title", "Fictional pollen") }),
        formCase(source("MedicalHistoryScreen", "MedicalHistoryContent", "createRecord"), "people", "records",
            """{"id":"saved-1","member_id":"mem-1","record_type":"condition","title":"Fictional condition"}""",
            fixture = { api.on("$base/events", "[]").on("$base/lab-panels", "[]").on("$base/episodes", "[]").on("$base/immunizations", "[]").on("$base/members/mem-1/hubs", "[]"); viewModel() },
            host = { MedicalHistoryScreen(vm, session, "mem-1") }, fill = { tap("Add a record"); text("Title", "Fictional condition") },
            save = { tap("Save") }, locked = { locked("Title", "Fictional condition") }),
        personRecordCase(1, true), personRecordCase(2, false),
        formCase(source("PersonScreen", "PersonScreen", "createRelationship"), "people", "relationships", createdRelationship,
            fixture = { personReads(); api.on("$base/members", gson.toJson(listOf(onboardingSelf, MemberDto("mem-2", "Fictional relative")))) },
            host = { PersonScreen(vm, session, "mem-1", {}, today = day, showHouseholdRail = false) },
            fill = { tap("Profile"); tap("Add relationship"); tap("Sibling") }, save = { tap("Save") }, locked = { actionLocked("Sibling") }),
        formCase(source("PersonScreen", "GiveLoginAccessDialog", "inviteMember"), "people", "units/$FAMILY_ID/invitations", invitation,
            fixture = { personReads(); api.on("$base/members/mem-1", gson.toJson(MemberDto("mem-1", "Fictional person"))) },
            host = { PersonScreen(vm, session, "mem-1", {}, today = day, showHouseholdRail = false) },
            fill = { tap("Manage"); tap("Give login access"); text("Their email", "reader@example.test") }, save = { tap("Create invite") }, locked = { locked("Their email", "reader@example.test") }),
        formCase(source("PersonScreen", "DosesSection", "logDose"), "tracking", "doses", queueAck,
            fixture = { api.on("$base/doses", "[]") },
            host = { ScreenColumn("Person") { DosesSection(repo, FAMILY_ID, "mem-1", true, "Fictional person", captureInstant = { java.time.Instant.ofEpochMilli(clock).toString() }) } },
            fill = { tap("Log dose"); text("Name (e.g. Insulin rapid)", "Fictional insulin"); text("Amount", "4") },
            save = { tap("Save dose") }, locked = { locked("Name (e.g. Insulin rapid)", "Fictional insulin") }),
        formCase(source("UsersScreen", "UsersScreen", "inviteMember"), "people", "units/$FAMILY_ID/invitations", invitation,
            fixture = { api.on("units/$FAMILY_ID/invitations", "[]").on("$base/memberships", """[{"user_id":"user-1","display_name":"Fictional person","email":"person@example.test","role":"owner","is_self":true,"member_id":"mem-1"}]""") },
            host = { UsersScreen(repo, session) }, fill = { tap("Invite"); text("Email", "reader@example.test") }, save = { tap("Send invite") }, locked = { locked("Email", "reader@example.test") }),
        // The person and their relationship are ONE POST /members on every add-person form.
        formCase(source("TreeScreen", "TreeContent", "createMember"), "people", "members", createdMember,
            fixture = { treeReads() }, host = { TreeScreen(vm, session, {}) }, fill = { fillRelative() }, save = { tap("Add Fictional") }, locked = { locked("Full name", "Fictional relative") },
            afterReplay = { assertWriteCount("relationships", 0) }),
        formCase(source("OnboardingScreens", "OnboardMemberForm", "createMember"), "people", "members", createdMember,
            fixture = { viewModel() },
            host = { OnboardingHost("member") }, fill = { skipOnboardingTo("member"); text("Their name", "Fictional relative"); tap("Father") }, save = { tap("Save") }, locked = { locked("Their name", "Fictional relative") },
            afterReplay = { assertWriteCount("relationships", 0) }),
        formCase(source("FamilyHistoryCapture", "FamilyHistoryCapture", "createMember"), "people", "members", createdMember,
            fixture = { treeReads() }, host = { FamilyHistoryScreen(repo, session) },
            fill = { openHistoryCapture(); chooseRelationship("Father"); text("Full name", "Fictional relative"); date("Date of birth", "01011980") },
            save = { tap("Save relative") }, locked = { locked("Full name", "Fictional relative") },
            afterReplay = { assertWriteCount("relationships", 0) }),
        formCase(source("FamilyHistoryCapture", "FamilyHistoryCapture", "createRecord"), "people", "records",
            """{"id":"saved-1","member_id":"member-new","record_type":"condition","title":"Fictional condition","is_hereditary":true}""",
            fixture = { treeReads() }, host = { FamilyHistoryScreen(repo, session) },
            fill = { openHistoryCapture(); chooseRelationship("Father"); text("Full name", "Fictional relative"); date("Date of birth", "01011980"); tap("Save relative"); text("Title", "Fictional condition") },
            save = { tap("Save") }, locked = { locked("Title", "Fictional condition") },
            afterReplay = { assertWriteCount("members", 1) }),
        formCase(source("OnboardingScreens", "OnboardRecordForm", "createRecord"), "people", "records",
            """{"id":"saved-1","member_id":"mem-1","record_type":"condition","title":"Fictional condition"}""",
            fixture = { viewModel() }, host = { OnboardingHost("record") },
            fill = { skipOnboardingTo("record"); text("What is it? (e.g. Asthma)", "Fictional condition") }, save = { tap("Save") }, locked = { locked("What is it? (e.g. Asthma)", "Fictional condition") }),
        formCase(source("OnboardingScreens", "OnboardMeasurementForm", "logMeasurement"), "tracking", "measurements", queueAck,
            fixture = { viewModel() }, host = { OnboardingHost("measurement") }, fill = { skipOnboardingTo("measurement"); text("Value (kg)", "72.5") },
            save = { tap("Save") }, locked = { locked("Value (kg)", "72.5") }),
        formCase(source("IntakeWizard", "IntakeWizardBody", "submitIntake"), "people", "members/mem-1/intake-submissions",
            """{"id":"saved-1","member_id":"mem-1","status":"applied","source":"local","created_at":"2026-10-16T12:00:00Z","summary":{}}""",
            fixture = { assessmentReads(); api.on("$base/intake-catalog", gson.toJson(IntakeCatalogOut(1, listOf(IntakeGroup("demographics", "About you", kind = "fields", questions = listOf(IntakeField("sex", "demographics", "text", "Sex"))))))) },
            host = {
                val visible = androidx.compose.runtime.remember { androidx.compose.runtime.mutableStateOf(true) }
                androidx.compose.material3.TextButton(onClick = { visible.value = true }) { androidx.compose.material3.Text("Reopen intake") }
                IntakeWizard(repo, FAMILY_ID, "mem-1", "Fictional person", open = visible.value,
                    onDismiss = { visible.value = false }, onApplied = { completed++; visible.value = false })
            },
            fill = { text("Sex", "female"); tap("Next") }, save = { tap("Submit") },
            locked = { compose.onNodeWithText("Review & submit").assertExists(); actionLocked("Back") }),
        calendarCase("resolveEvent", 1), calendarCase("createEvent", 1), calendarCase("createEvent", 2),
        formCase(source("ScreeningScreen", "ScreeningScreen", "createEvent"), "clinical", "events", event,
            fixture = { api.on("$base/events", "[]").on("$base/members/mem-1/hereditary-risk", "[]"); api.on("$base/members", gson.toJson(listOf(onboardingSelf))) },
            host = { ScreeningScreen(repo, session) },
            // Schedule lives on the card a tapped screening row opens (one list, not two).
            fill = { tap("Cervical screening (smear test)"); compose.awaitText("Schedule"); compose.onAllNodes(hasText("Schedule") and hasClickAction()).onFirst().performScrollTo().performClick(); date("Date", "01012099") },
            save = { tap("Schedule") }, locked = { actionLocked("Schedule"); compose.onNodeWithText(fmtDate("2099-01-01")).assertExists() }),
    )
    private fun personRecordCase(occurrence: Int, allergy: Boolean) = formCase(source("PersonScreen", "PersonHealthSections", "createRecord", occurrence),
        "people", "records", """{"id":"saved-1","member_id":"mem-1","record_type":"${if (allergy) "allergy" else "condition"}","title":"Fictional condition"}""",
        fixture = { personReads() }, host = { PersonScreen(vm, session, "mem-1", {}, today = day, showHouseholdRail = false) },
        fill = { tap("Profile"); tap(if (allergy) "Add allergy / intolerance" else "Add record"); text("Title", "Fictional condition") },
        save = { tap("Save") }, locked = { locked("Title", "Fictional condition") })
    private fun calendarCase(call: String, occurrence: Int) = formCase(source("CalendarScreen", "EventAgendaContent", call, occurrence), "people",
        if (call == "resolveEvent") "events/event-1/resolve" else "events", event,
        // The calendar also reads the regimen for its dose markers; the strict fake needs it.
        fixture = { api.on("$base/supplements", "[]").on("$base/events", if (call == "createEvent" && occurrence == 2) "[]" else """[{"id":"event-1","member_id":"mem-1","title":"Fictional appointment","event_type":"appointment","status":"scheduled","scheduled_for":"2026-10-15"}]""") },
        host = { CalendarScreen(repo, session, {}, preselectMemberId = "mem-1", today = day) },
        fill = {
            if (call == "createEvent" && occurrence == 2) { tap("Add an event"); text("Title", "Fictional appointment") }
            else { tap("Fictional appointment"); if (call == "createEvent") { tap("Reschedule"); date("New date", "01012027") } }
        }, save = { tap(if (call == "resolveEvent") "Attended" else if (occurrence == 1) "Reschedule" else "Save") },
        locked = {
            if (call == "createEvent" && occurrence == 2) locked("Title", "Fictional appointment")
            else { Assert.assertTrue("the event stays shown", compose.countOf("Fictional appointment") > 0); actionLocked("Edit") }
        })

    private val routine = RoutineOut("routine-1", "Fictional strength", member_id = "mem-1",
        exercises = listOf(RoutineExerciseDto(name = "Squat", sets = listOf(RoutineSetDto(weight = 50.0, reps = 8)))))
    private fun exerciseReads() {
        api.on("$base/workout-sessions", "[]").on("$base/workout-routines", gson.toJson(listOf(routine)))
            .on("$base/workout-plans", "[]").on("$base/workout-goal", gson.toJson(WorkoutGoalOut("mem-1")))
            .on("$base/exercise-catalog", "[]").on("units/$FAMILY_ID/connections", "[]")
        assessmentReads()
        PendingTrackStore.key = { javax.crypto.spec.SecretKeySpec(ByteArray(32) { 7 }, "AES") }
        compose.runSessionIo { WorkoutDraftStore.clear(RuntimeEnvironment.getApplication()); PendingTrackStore.clear(RuntimeEnvironment.getApplication()); repo.tokens.save(TokenPair("access", "refresh")) }
    }
    private fun expandExercise() { tap("▸  Workouts, goals & details"); compose.settleFakeApi(); tap("▸  Manage routines, plans & goal") }
    private fun exerciseCases() = listOf(
        formCase(source("ExerciseScreen", "ExerciseScreen", "resolveEvent"), "exercise_uploads", "events/event-1/resolve", event,
            fixture = { exerciseReads(); api.on("$base/events", """[{"id":"event-1","member_id":"mem-1","event_type":"class","scheduled_for":"2026-10-16","status":"scheduled","title":"Fictional Pilates"}]""") },
            host = { ExerciseScreen(repo, session, "mem-1", view = "classes", todayDate = day) },
            fill = { compose.awaitText("Fictional Pilates") }, save = { tap("Attended") }, locked = { actionLocked("Attended") }),
        formCase(source("ExerciseScreen", "ExerciseScreen", "copyRoutine"), "exercise_uploads", "connections/connection-1/copy-routine", gson.toJson(routine.copy(id = "saved-1")),
            fixture = {
                exerciseReads()
                api.on("units/$FAMILY_ID/connections", gson.toJson(listOf(ConnectionOut("connection-1", "accepted", "incoming", "family-2", "Fictional family"))))
                    .on("connections/connection-1/shared-routines", gson.toJson(listOf(routine)))
            }, host = { ExerciseScreen(repo, session, "mem-1", todayDate = day) }, fill = { expandExercise() },
            save = { tap("Copy") }, locked = { actionLocked("Copy") }),
        formCase(source("ExerciseScreen", "ExerciseScreen", "createWorkoutPlan"), "exercise_uploads", "workout-plans", gson.toJson(WorkoutPlanOut("saved-1", "Fictional rotation")),
            fixture = { exerciseReads() }, host = { ExerciseScreen(repo, session, "mem-1", todayDate = day) },
            fill = { expandExercise(); tap("New plan"); text("Plan name (e.g. PPL)", "Fictional rotation"); tap("Fictional strength") },
            save = { tap("Create") }, locked = { locked("Plan name (e.g. PPL)", "Fictional rotation") }),
        formCase(source("ClassBookingDialog", "submit", "createEvent"), "exercise_uploads", "events", event,
            fixture = { exerciseReads() }, host = { ExerciseScreen(repo, session, "mem-1", view = "classes", todayDate = day) },
            fill = { tap("Book a class"); text("Title", "Fictional Pilates") }, save = { tap("Save") },
            locked = { locked("Title", "Fictional Pilates"); actionLocked("Save") }),
        workoutCase("saveSession", "logWorkout", 1, "summary"),
        workoutCase("WorkoutEditorDialog", "saveSession", 1, "direct"),
        workoutCase("WorkoutEditorDialog", "saveSession", 2, "retry"),
        workoutCase("WorkoutEditorDialog", "saveSession", 3, "summary"),
        routineCase("replaceRoutine", "createRoutine", 1, "edit"),
        routineCase("WorkoutEditorDialog", "replaceRoutine", 1, "edit"),
        routineCase("WorkoutEditorDialog", "replaceRoutine", 2, "started"),
        routineCase("WorkoutEditorDialog", "createRoutine", 1, "new"),
        formCase(source("ExerciseScreen", "WorkoutEditorDialog", "createExercise"), "exercise_uploads", "exercise-catalog",
            gson.toJson(ExerciseCatalogItemOut("saved-1", "Fictional balance", measurement_type = "duration", is_custom = true)),
            fixture = { exerciseReads() },
            host = { WorkoutEditorDialog(repo, FAMILY_ID, "mem-1", day.toString(), null, emptyList(), onDismiss = {}, onSaved = { completed++ }) },
            fill = { text("Search exercises to add", "Fictional balance"); tap("Add \"Fictional balance\" as custom"); tap("Duration") },
            save = { tap("Add") }, locked = { compose.onNodeWithText("Duration").assertIsSelected().assertIsNotEnabled() }),
        gpsCase("saveTrack", "logWorkout", 1, false),
        gpsCase("GpsRecorderCard", "saveTrack", 1, false),
        gpsCase("GpsRecorderCard", "saveTrack", 2, true),
    ) + uploadCases() + regimenCases()
    private fun workoutCase(declaration: String, call: String, occurrence: Int, mode: String): CreateRetryCase {
        // "retry": a captured workout restored from its draft (crash / reopen) — its "Retry save"
        // sends the draft's frozen body under the draft's key through the canonical attempt.
        val restored = if (mode == "retry") WorkoutDraftData(FAMILY_ID, "mem-1", day.toString(), title = "Fictional run",
            activity = "running", durationInput = "30", submissionKey = "fictional-draft-key-0001",
            submissionBody = gson.toJson(WorkoutSessionCreate("mem-1", day.toString(), "running", title = "Fictional run", duration_min = 30.0))) else null
        return formCase(source("ExerciseScreen", declaration, call, occurrence), "exercise_uploads", "workout-sessions", queueAck,
            fixture = { exerciseReads() },
            host = { WorkoutEditorDialog(repo, FAMILY_ID, "mem-1", day.toString(), null, emptyList(), prefillActivity = "running",
                initialDraft = restored, historyAvailable = mode == "summary", onDismiss = {}, onSaved = { completed++ }) },
            fill = {
                if (mode == "retry") compose.awaitText("Retry captured workout")
                else { text("Workout name", "Fictional run"); text("Duration (mm:ss or minutes, optional)", "30") }
                if (mode == "summary") tap("Log")
            }, save = { tap(when (mode) { "summary" -> "Done"; "retry" -> "Retry save"; else -> "Log" }) },
            locked = { locked("Workout name", "Fictional run") })
    }
    private fun routineCase(declaration: String, call: String, occurrence: Int, mode: String) = formCase(source("ExerciseScreen", declaration, call, occurrence),
        "exercise_uploads", "workout-routines", gson.toJson(routine.copy(id = "saved-1", name = "Fictional revised routine")),
        fixture = { exerciseReads(); api.onMethod("$base/workout-routines/routine-1", "DELETE", "", 204) },
        host = { WorkoutEditorDialog(repo, FAMILY_ID, "mem-1", day.toString(), null, emptyList(),
            prefill = listOf(WorkoutExerciseDto(name = "Squat", sets = listOf(WorkoutSetDto(weight = 50.0, reps = 8)))),
            startedFromRoutine = if (mode == "started") routine else null, routineEdit = if (mode == "edit") routine else null,
            onRoutineSaved = { routineCompleted++ }, onDismiss = {}, onSaved = { completed++ }) },
        fill = { text("Workout name", "Fictional revised routine") },
        save = { tap(when (mode) { "edit" -> "Update routine"; "started" -> "Update routine “Fictional strength”"; else -> "Save as routine" }) },
        locked = { locked("Workout name", "Fictional revised routine") },
        afterReplay = { if (mode != "new") assertWriteCount("workout-routines/routine-1", 1, "DELETE") })
    private fun gpsCase(declaration: String, call: String, occurrence: Int, finish: Boolean) = formCase(source("ExerciseScreen", declaration, call, occurrence),
        "exercise_uploads", "workout-sessions", queueAck,
        fixture = {
            exerciseReads()
            val points = listOf(RoutePoint(51.0, -0.1, t = 1792152000.0), RoutePoint(51.001, -0.1, t = 1792152060.0))
            if (finish) { com.dossiermd.notify.RouteRecorder.begin("mem-1"); com.dossiermd.notify.RouteRecorder.points.addAll(points) }
            else compose.runSessionIo { PendingTrackStore.save(RuntimeEnvironment.getApplication(), PendingTrackData(points, clock, "2026-10-16T12:01:00Z", "running", "mem-1")) }
        }, host = { ExerciseScreen(repo, session, "mem-1", view = "cardio", todayDate = day) },
        // A stashed track opens the "Record a run or ride" disclosure by itself, as recording does.
        fill = { compose.awaitText(if (finish) "Pause" else "Discard track") },
        save = { tap(if (finish) "Finish & save" else "Retry save") },
        locked = { compose.onNodeWithText("Discard track").assertExists(); Assert.assertEquals(2, compose.runSessionIo { PendingTrackStore.load(RuntimeEnvironment.getApplication()) }?.points?.size) })

    private val supplementJson = """{"id":"supp-1","member_id":"mem-1","kind":"medication","active":true,"name":"Fictional medicine","dose":10,"dose_unit":"mg","frequency":"daily","target_per_day":1,"started_on":"2026-01-01","timing":"morning"}"""
    private fun regimenReads() {
        api.on("$base/supplements", "[$supplementJson]").on("$base/supplement-intakes", "[]")
            .on("$base/members/mem-1/trigger-analysis", """{"status":"locked","findings":[]}""")
            .on("$base/supplement-catalog", "[]")
        viewModel()
    }
    /** What UndoHost does when the five-second window ends: claim the pending write and commit it. */
    private fun closeDoseUndoWindow() = compose.runOnIdle {
        val state = vm.doseLogFor(session)
        state.undo.flush()?.let { write -> state.commitScope.launch { write() } }
    }
    @Composable private fun RegimenHost(hostSession: Session = session) {
        SupplementsScreen(vm, hostSession, kind = "medication", preselectMemberId = "mem-1", day = day,
            captureInstant = { java.time.Instant.ofEpochMilli(clock).toString() }, presentationAt = java.time.Instant.parse(moment))
    }
    private fun regimenCases() = listOf(
        // Both reminder choices share ONE keyed send; the adjusted dose is its case.
        notificationCase("SupplementTakeDialog", "logTaken", true, 1),
        formCase(source("MainViewModel", "doseLogFor", "logSupplementIntake"), "clinical", "supplements/supp-1/log", queueAck,
            fixture = { regimenReads() }, host = { RegimenHost() }, fill = { compose.awaitText("Fictional medicine 10 mg") },
            // The regimen footer's Undo window does not elapse on this test clock; close it the way
            // its UndoHost does at expiry (flush, then commit on the dose state's own scope).
            save = { description("Log dose · Fictional medicine"); closeDoseUndoWindow() },
            locked = { compose.onNodeWithContentDescription("Log dose · Fictional medicine").assertIsNotEnabled() }),
        formCase(source("SupplementsScreen", "RegimenContent", "logSupplementIntake", 1), "clinical", "supplements/supp-1/log", queueAck,
            fixture = { regimenReads() }, host = { RegimenHost() },
            fill = { tap("Fictional medicine 10 mg"); tap("Earlier…") }, save = { tap("Log") },
            // Cancel stays usable on an unresolved attempt (it asks before leaving, like every
            // retained form); Log and the date/time are what lock.
            locked = { compose.onNodeWithText("Log earlier dose").assertExists()
                compose.onNode(hasText("Log", substring = false) and hasAnyAncestor(isDialog())).assertIsNotEnabled()
                compose.onNode(hasContentDescription("Date picker") and hasAnyAncestor(isDialog())).assertIsNotEnabled()
                compose.onNode(hasContentDescription("Time picker") and hasAnyAncestor(isDialog())).assertIsNotEnabled() }),
        supplementCreateCase(true), supplementCreateCase(false), supplyStockCase(),
        formCase(source("SupplementsScreen", "MedChangeCard", "logEpisode"), "clinical", "episodes", queueAck,
            // The titration tracker renders only under the trigger_finder flag (RegimenContent).
            fixture = { regimenReads(); api.on("$base/episodes", "[]") }, host = { RegimenHost(session.copy(featureFlags = session.featureFlags + ("trigger_finder" to true))) },
            // The tracker lives on the "All regimens" view (SupplementsScreen), not "Today".
            fill = { tap("All regimens"); tap("Log a change"); text("Medication", "Fictional medicine"); text("From", "10 mg"); text("To", "8 mg") },
            save = { tap("Save") }, locked = { locked("Medication", "Fictional medicine"); locked("To", "8 mg") }),
    )
    private fun notificationCase(declaration: String, call: String, adjusted: Boolean, occurrence: Int) = formCase(
        source("NotificationsScreen", declaration, call, occurrence), "clinical", "supplements/supp-1/log", queueAck,
        fixture = {
            api.on("$base/supplements", "[$supplementJson]")
                .on("$base/notifications", """[{"id":"notice-1","kind":"reminder","event_type":"supplement","title":"Fictional reminder","body":"Fictional medicine is due","read":false,"created_at":"2026-10-16T12:00:00Z","member_id":"mem-1","supplement_id":"supp-1"}]""")
                .onMethod("$base/notifications/notice-1/read", "POST", "{}")
        }, host = { NotificationsScreen(repo, session, {}, {}) },
        fill = { tap("Fictional reminder"); if (adjusted) { tap("Taken — adjust"); text("Dose taken", "8 mg") } },
        save = { tap(if (adjusted) "Log adjusted" else "Taken as prescribed") },
        locked = { if (adjusted) locked("Dose taken", "8 mg") else actionLocked("Taken — adjust") })
    /** Medication supply: a refill from the regimen card's supply block — ONE keyed
     *  POST, answered with the whole item (TWIN: web SupplyPanel.tsx StockDialog, iOS SupplyPanel). */
    private val trackedSupplementJson = """{"id":"supp-1","member_id":"mem-1","kind":"medication","active":true,"name":"Fictional medicine","supply":{"unit":"tablet","per_dose":1,"pack_size":30,"warn_days":7,"warn_left":5,"on_hand":23,"status":"ok","as_needed":false,"days_left":12,"enough_until":"2026-10-28","as_of":"2026-10-16"}}"""
    private fun supplyStockCase() = formCase(source("SupplyPanel", "StockDialog", "recordSupplyStock"), "clinical",
        "supplements/supp-1/stock", trackedSupplementJson, status = 200,
        fixture = {}, host = { SupplyPanel(repo, FAMILY_ID, gson.fromJson(trackedSupplementJson, SupplementOut::class.java), editable = true) },
        fill = { tap("Refilled"); text("Amount added", "30") }, save = { tap("Add to supply") },
        locked = { locked("Amount added", "30") })
    private fun supplementCreateCase(catalog: Boolean) = formCase(source("SupplementsScreen", "AddSupplementDialog", if (catalog) "createSupplementCatalog" else "addSupplement"),
        "clinical", if (catalog) "supplement-catalog" else "supplements",
        if (catalog) """{"id":"saved-1","kind":"medication","name":"Fictional medicine","is_custom":true}""" else supplementJson,
        fixture = { api.on("$base/supplement-catalog", "[]").onMethod("$base/supplements", "POST", supplementJson, 201) },
        host = { AddSupplementDialog(repo, FAMILY_ID, "mem-1", listOf(onboardingSelf), {}, kind = "medication",
            defaultPrivate = false, onAuthorizationError = { false }, onDismiss = {}, onSaved = { completed++ }) },
        fill = { tap("Custom"); text("Name", "Fictional medicine"); compose.toggleDoseNotKnown(); if (catalog) description("Save to my medications for next time") }, save = { tap("Add medication") },
        locked = { locked("Name", "Fictional medicine") },
        afterReplay = { if (catalog) assertWriteCount("supplements", 1) })

    private class Picker(var next: android.net.Uri, val cameraBytes: ByteArray? = null) : androidx.activity.result.ActivityResultRegistryOwner {
        override val activityResultRegistry = object : androidx.activity.result.ActivityResultRegistry() {
            override fun <I, O> onLaunch(requestCode: Int, contract: androidx.activity.result.contract.ActivityResultContract<I, O>, input: I, options: androidx.core.app.ActivityOptionsCompat?) {
                when (contract) {
                    is androidx.activity.result.contract.ActivityResultContracts.RequestPermission -> dispatchResult(requestCode, true)
                    is androidx.activity.result.contract.ActivityResultContracts.TakePicture -> {
                        RuntimeEnvironment.getApplication().contentResolver.openOutputStream(input as android.net.Uri)!!.use { it.write(requireNotNull(cameraBytes)) }
                        dispatchResult(requestCode, true)
                    }
                    is androidx.activity.result.contract.ActivityResultContracts.GetMultipleContents, is androidx.activity.result.contract.ActivityResultContracts.OpenMultipleDocuments -> dispatchResult(requestCode, listOf(next))
                    else -> dispatchResult(requestCode, next)
                }
            }
        }
    }
    private val files = mutableListOf<java.io.File>()
    private fun file(suffix: String, bytes: ByteArray): java.io.File = java.io.File.createTempFile("write-retry-", suffix, RuntimeEnvironment.getApplication().cacheDir)
        .also { it.writeBytes(bytes); files.add(it) }
    @Composable private fun Picked(picker: Picker, content: @Composable () -> Unit) {
        androidx.compose.runtime.CompositionLocalProvider(androidx.activity.compose.LocalActivityResultRegistryOwner provides picker, content = content)
    }
    private fun uploadCases() = listOf(
        // The view model's upload functions are the shared adapter the canonical
        // sheets send through (manifest: headless); the sheets' own cases cover that path.
        documentCase("Documents", "DocumentsContent", false),
        documentCase("Documents", "DocumentsContent", true),
        documentCase("OnboardingScreens", "doUpload", false),
        mealPhotoCase("upload", "uploadMealPhoto", 1, false), mealPhotoCase("EstimateTab", "upload", 1, true), mealPhotoCase("EstimateTab", "upload", 2, false),
        formCase(source("FoodEstimate", "EstimateTab", "logFoodBatch"), "exercise_uploads", "food-entries/batch",
            """{"id":"mem-1","idempotent_replay":true}""", status = 200,
            fixture = { api.onMethod("$base/food-estimate", "POST", """{"items":[{"name":"Fictional porridge","serving_unit":"g","quantity":1,"nutrients":{"calories":320},"source":"text_estimate","confidence":0.8}],"ai_disclosure":"Check these fictional estimates."}""") },
            host = { EstimateTab(repo, FAMILY_ID, "mem-1", day.toString(), "breakfast", null, false, null, {}, {}, { completed++ }) },
            fill = { text("Describe your meal", "Fictional porridge"); tap("Estimate") }, save = { tap("Save 1 item(s)") },
            locked = { compose.onNodeWithText("Fictional porridge").assertExists(); actionLocked("Start over") }),
        routeImportCase(), extractedReadingCase(), annotationCase(), voiceCase(), pregnancyReviewCase(),
    )
    private fun documentCase(fileName: String, declaration: String, collection: Boolean): CreateRetryCase {
        lateinit var picker: Picker
        val onboarding = fileName == "OnboardingScreens"
        return formCase(source(fileName, declaration, if (collection) "uploadCollection" else "uploadDocument"), "exercise_uploads",
            if (collection) "collections" else "documents",
            if (collection) """{"id":"saved-1","member_id":"mem-1","name":"Fictional scans","document_type":"imaging","document_count":1,"size_bytes":32,"documents":[]}"""
            else """[{"id":"saved-1","member_id":"mem-1","filename":"fictional.pdf","content_type":"application/pdf","document_type":"other","size_bytes":32,"linked_record_ids":[],"tags":[]}]""",
            fixture = {
                picker = Picker(android.net.Uri.fromFile(file(".pdf", "%PDF-1.4\nFictional café report\n%%EOF".toByteArray())))
                api.on("$base/documents", "[]").on("$base/collections", "[]"); viewModel()
                // The wizard's last step finishing records onboarding.welcome = "done" (PATCH /me).
                if (onboarding) api.onMethod("me", "PATCH", gson.toJson(session.me))
            }, host = { Picked(picker) { if (onboarding) OnboardingHost("document") else DocumentsScreen(vm, session, onOpenCollection = {}) } },
            fill = {
                if (onboarding) { skipOnboardingTo("document"); tap("Choose a file") }
                else { tap("Choose a file"); if (collection) { tap("Folder or scan series"); text("Study name (e.g. Brain MRI 2024)", "Fictional scans"); tap("Choose files or a .zip") } else tap("Choose file") }
            }, save = { tap(if (onboarding) "Save" else if (collection) "Upload 1 file(s)" else "Upload") },
            locked = { if (collection) locked("Study name (e.g. Brain MRI 2024)", "Fictional scans") else actionLocked(if (onboarding) "File selected" else "Choose another") })
    }
    private fun mealPhotoCase(declaration: String, call: String, occurrence: Int, camera: Boolean): CreateRetryCase {
        lateinit var picker: Picker
        return formCase(source("FoodEstimate", declaration, call, occurrence), "exercise_uploads", "meal-photos",
            """{"id":"saved-1","member_id":"mem-1","logged_on":"2026-10-16","meal":"breakfast"}""",
            fixture = {
                val image = android.graphics.Bitmap.createBitmap(2, 2, android.graphics.Bitmap.Config.ARGB_8888)
                val bytes = java.io.ByteArrayOutputStream().use { stream -> image.compress(android.graphics.Bitmap.CompressFormat.JPEG, 95, stream); stream.toByteArray() }
                image.recycle(); picker = Picker(android.net.Uri.fromFile(file(".jpg", bytes)), bytes)
            }, host = { Picked(picker) { EstimateTab(repo, FAMILY_ID, "mem-1", day.toString(), "breakfast", null, true, null, { completed++ }, {}, {}) } },
            fill = { text("Describe your meal", "Fictional café breakfast") }, save = { tap(if (camera) "Photograph the plate" else "Choose a photo") },
            locked = { actionLocked("Choose a photo"); locked("Describe your meal", "Fictional café breakfast") })
    }
    private fun routeImportCase(): CreateRetryCase {
        lateinit var picker: Picker
        return formCase(source("RouteImportState", "retry", "importWorkoutRoute"), "exercise_uploads", "workout-sessions/import", """{"id":"saved-1","member_id":"mem-1","performed_on":"2026-10-16","activity_type":"running","exercises":[]}""",
            fixture = { exerciseReads(); picker = Picker(android.net.Uri.fromFile(file(".gpx", """<gpx version="1.1"><trk><name>Fictional run</name><trkseg><trkpt lat="51.0" lon="-0.1"><time>2026-10-16T12:00:00Z</time></trkpt><trkpt lat="51.001" lon="-0.1"><time>2026-10-16T12:01:00Z</time></trkpt></trkseg></trk></gpx>""".toByteArray()))) },
            host = { Picked(picker) { ExerciseScreen(repo, session, "mem-1", view = "cardio", todayDate = day) } },
            fill = { tap("▸  Workouts, goals & details") }, save = { tap("Import route") },
            locked = { compose.onNodeWithText("Selected route:", substring = true).assertExists(); actionLocked("Import route") })
    }
    private fun extractedReadingCase() = formCase(source("ParseDocumentScreen", "saveReadings", "logMeasurement"), "exercise_uploads", "measurements", queueAck,
        fixture = {
            val document = """{"id":"doc-1","member_id":"mem-1","filename":"Fictional report.pdf","content_type":"application/pdf","document_type":"lab_report","size_bytes":32,"parse_status":"parsed","scan_status":"clean","linked_record_ids":[],"tags":[],"extracted_count":1}"""
            api.on("$base/documents", "[$document]").on("$base/documents/doc-1", document)
                .on("$base/documents/doc-1/extract", """{"member_id":"mem-1","text_preview":"Fictional weight 72.5 kg","candidates":[{"metric_type":"weight","value":72.5,"unit":"kg","label":"Weight","context":"Fictional weight 72.5 kg","source":"regex","confidence":0.9,"measured_at":"2026-10-16T12:00:00Z"}]}""")
                .on("$base/documents/doc-1/lab-extract", """{"member_id":"mem-1","candidates":[]}""")
                .on("$base/lab-catalog", """{"analytes":[],"panels":[]}""").on("$base/lab-panels", "[]")
        }, host = { ParseDocumentScreen(repo, session, "doc-1") }, fill = { compose.awaitText("Import 1 reading") },
        save = { tap("Import 1 reading") }, locked = {
            // The review list is behind the extraction loader until the lab-extract read also lands.
            waitOrShow("the frozen reading row") { pumpMainLooper(); present("72.5") }
            compose.onNodeWithText("72.5").assertExists(); actionLocked("Discard")
        })
    private fun annotationCase() = formCase(source("MeasurementsScreen", "MeasurementsContent", "createAnnotation"), "tracking", "measurement-annotations",
        """{"id":"saved-1","member_id":"mem-1","metric_type":"weight","at":"2026-10-16T12:00:00Z","note":"Fictional café note"}""",
        fixture = {
            api.on("$base/measurements", """[{"id":"reading-1","member_id":"mem-1","metric_type":"weight","value":72.5,"unit":"kg","measured_at":"2026-10-16T12:00:00Z"}]""")
                .on("$base/measurement-annotations", "[]").on("$base/workout-sessions", "[]").on("$base/supplements", "[]").on("$base/supplement-intakes", "[]").on("$base/doses", "[]").on("$base/episodes", "[]")
                .on("$base/measurements/summary", """{"member_id":"mem-1","series":[]}""")
                .on("$base/measurements/daily", """{"coverage":{"complete":true,"rebuilding":false,"truncated":false},"days":[]}""")
                .on("$base/measurements/series", """[{"metric_type":"weight","unit":"kg","count":1,"latest_at":"2026-10-16T12:00:00Z"}]""")
            viewModel()
        }, host = { MeasurementsScreen(vm, session, "mem-1", "weight", currentDay = day, currentTimeMillis = clock, onLogReading = { _, _, _ -> }, readClock = { clock }) },
        fill = { tap("Chart notes (0)"); text("Note (e.g. started insulin)", "Fictional café note") }, save = { tap("Add note") },
        locked = { locked("Note (e.g. started insulin)", "Fictional café note") })

    private fun voiceCase() = formCase(source("VoiceAssistant", "confirm", "voiceIntentApplyBatch"), "exercise_uploads", "voice-intent/apply-batch",
        """{"results":[],"idempotent_replay":true}""", status = 200,
        fixture = {
            // The server always sends an action's list fields (VoiceAction defaults); Gson leaves
            // an absent one null. The assistant also reads the regimen for its supplement names.
            api.on("$base/supplements", "[]")
            api.onMethod("$base/voice-intent", "POST", """{"kind":"measurement","confidence":1.0,"transcript":"Fictional weight 72.5 kilograms","member_id":"mem-1","member_name":"Fictional person","summary":"Weight 72.5 kg","metric_type":"weight","value":72.5,"unit":"kg","candidates":[],"actions":[{"kind":"measurement","confidence":1.0,"member_id":"mem-1","member_name":"Fictional person","summary":"Weight 72.5 kg","metric_type":"weight","value":72.5,"unit":"kg","candidates":[],"journal_tags":[],"food_items":[]}]}""")
        }, host = {
            val open = androidx.compose.runtime.remember { androidx.compose.runtime.mutableStateOf(true) }
            androidx.compose.material3.TextButton(onClick = { open.value = true }) { androidx.compose.material3.Text("Reopen voice") }
            VoiceAssistant(repo, session, { open.value = false }, initialMemberId = "mem-1", today = day, autoStart = false, open = open.value)
        },
        fill = { tap("Type instead"); text("Type what to log", "Fictional weight 72.5 kilograms"); tap("Parse") },
        // The confirm card is taller than the sheet: scroll its Save into the window first.
        save = { val confirm = hasTestTag("voice-confirm-save"); awaitNode(confirm); clickChosen(confirm, -1) },
        locked = { compose.onNodeWithText("Weight 72.5 kg", substring = true).assertExists(); actionLocked("Start over") })
    private fun pregnancyReviewCase() = formCase(source("PregnancyScreen", "ReviewPregnancySession", "logPregnancyEvent"), "tracking", "pregnancy-logs", queueAck,
        precommitFailureStatus = 422,
        fixture = {
            val folder = java.nio.file.Files.createTempDirectory("write-retry-vault").toFile().also { files.add(it) }
            val vault = com.dossiermd.data.offline.OfflineVault(folder) { javax.crypto.spec.SecretKeySpec(ByteArray(32) { 7 }, "AES") }
            vault.setActiveScope("user-1", FAMILY_ID)
            // A queued send needs a signed-in owner: a tokenless repository parks the capture and never sends it.
            repo = api.signedInRepository(vault, client = okhttp3.OkHttpClient.Builder().retryOnConnectionFailure(false).build())
            api.on("$base/pregnancies", """[{"id":"preg-1","member_id":"mem-1","last_period_date":"2026-03-12","started_on":"2026-03-12","active":true}]""")
                .on("$base/pregnancy-logs", "[]")
        }, host = { PregnancyScreen(repo, session, currentDay = day.toString(), nowMillis = { clock }) },
        fill = { tap("Start a contraction"); clock += 60_000; tap("Stop"); tap("Review session") },
        // Cancel stays usable on an unresolved attempt (it asks before leaving); Save locks.
        save = { tap("Save session") }, locked = { compose.onNodeWithContentDescription("Started time picker").assertIsNotEnabled(); actionLocked("Save session") })
    /**
     * The Health Connect cycle import is a HEADLESS run (no form, no
     * Retry — the manifest's `importCycle`/`startCycleImport` rows are `headless`), and each
     * imported day's POST carries its own Idempotency-Key minted before the write, so any re-send
     * of that request replays its receipt. A second import is a new attempt with new keys (the day
     * is an upsert).
     */
    @Test fun healthCycleImportKeysEachImportedDayPerRun() {
        // Driven at the repository: Robolectric reports Health Connect unavailable, so the Cycle
        // screen hides its import card; the real manager reads the fixture client below.
        api.on("$base/cycle-logs", "[]")
        installHealthCycleFixture()
        val keys = CopyOnWriteArrayList<String>()
        api.onMethodResponse("$base/cycle-logs", "POST") { request ->
            keys.add(request.getHeader("Idempotency-Key").orEmpty())
            MockResponse().setResponseCode(201).setHeader("Content-Type", "application/json")
                .setBody("""{"id":"saved-1","member_id":"mem-1","logged_on":"2026-10-16","flow":"medium","symptoms":[]}""")
        }
        val since = java.time.Instant.parse(moment).minus(java.time.Duration.ofDays(2))
        val until = java.time.Instant.parse(moment).plus(java.time.Duration.ofDays(1))
        repeat(2) {
            val result = kotlinx.coroutines.runBlocking { repo.importCycleFromHealthConnect(FAMILY_ID, "mem-1", since, until) }
            Assert.assertEquals(1, result.imported)
        }
        Assert.assertEquals(2, keys.size)
        keys.forEach { Assert.assertTrue(it, Regex("^[A-Za-z0-9_-]{8,64}$").matches(it)) }
        Assert.assertNotEquals("a new import run is a new attempt", keys[0], keys[1])
    }
    /** Device-provider fixture only: the real manager, repository and rendered CycleScreen still run. */
    private fun installHealthCycleFixture() {
        val grants = java.lang.reflect.Proxy.newProxyInstance(
            androidx.health.connect.client.PermissionController::class.java.classLoader,
            arrayOf(androidx.health.connect.client.PermissionController::class.java),
        ) { _, method, _ ->
            when (method.name) {
                "getGrantedPermissions" -> repo.health.cyclePermissions
                "toString" -> "CycleFixtureGrants"
                "hashCode" -> 0
                "equals" -> false
                else -> throw UnsupportedOperationException(method.name)
            }
        } as androidx.health.connect.client.PermissionController
        val client = java.lang.reflect.Proxy.newProxyInstance(
            androidx.health.connect.client.HealthConnectClient::class.java.classLoader,
            arrayOf(androidx.health.connect.client.HealthConnectClient::class.java),
        ) { _, method, args ->
            when (method.name) {
                "getPermissionController" -> grants
                "readRecords" -> {
                    val records: List<androidx.health.connect.client.records.Record> = when ((args!![0] as androidx.health.connect.client.request.ReadRecordsRequest<*>).recordType) {
                        androidx.health.connect.client.records.MenstruationFlowRecord::class -> listOf(androidx.health.connect.client.records.MenstruationFlowRecord(
                            time = java.time.Instant.parse(moment), zoneOffset = null,
                            metadata = androidx.health.connect.client.records.metadata.Metadata.manualEntry(),
                            flow = androidx.health.connect.client.records.MenstruationFlowRecord.FLOW_MEDIUM))
                        else -> emptyList()
                    }
                    androidx.health.connect.client.response.ReadRecordsResponse::class.java.getConstructor(List::class.java, String::class.java).newInstance(records, null)
                }
                "toString" -> "CycleFixtureClient"
                "hashCode" -> 0
                "equals" -> false
                else -> throw UnsupportedOperationException(method.name)
            }
        } as androidx.health.connect.client.HealthConnectClient
        com.dossiermd.health.HealthConnectManager::class.java.getDeclaredField("client\$delegate").apply { isAccessible = true }.set(repo.health, lazyOf(client))
    }

    // DOMAIN_CASES
}
