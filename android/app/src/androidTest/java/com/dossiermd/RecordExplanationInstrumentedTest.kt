package com.dossiermd

import androidx.activity.ComponentActivity
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.width
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.dossiermd.ui.theme.DossierMDTheme
import com.dossiermd.ui.theme.ThemeMode
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.test.platform.app.InstrumentationRegistry
import com.dossiermd.data.*
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.health.HealthConnectManager
import com.dossiermd.ui.*
import com.google.gson.Gson
import com.google.gson.JsonParser
import kotlinx.coroutines.runBlocking
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.*
import org.junit.*
import org.junit.Assert.*
import retrofit2.Retrofit
import retrofit2.converter.gson.GsonConverterFactory
import java.io.File
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import javax.crypto.spec.SecretKeySpec

class RecordExplanationInstrumentedTest {
    @get:Rule val compose = createAndroidComposeRule<ComponentActivity>()
    private val gson = Gson()
    private val server = MockWebServer()
    private val unexpected = java.util.Collections.synchronizedList(mutableListOf<String>())
    private val posted = java.util.Collections.synchronizedList(mutableListOf<String>())
    private val context get() = InstrumentationRegistry.getInstrumentation().targetContext
    private var comparisonOut: ExplanationOut? = null
    private val comparisonReads = java.util.concurrent.atomic.AtomicInteger(0)
    private lateinit var out: ExplanationOut
    private lateinit var preview: SourcePreviewOut
    private lateinit var repo: DossierMDRepository
    private lateinit var family: String
    private lateinit var source: SourceRef
    private var cacheDir: File? = null
    private var stopped = false
    @Volatile private var disconnected = false
    @Volatile private var denied = false
    @Volatile private var trackedState = ExplanationOutState.working
    private val trackedReads = java.util.concurrent.atomic.AtomicInteger(0)
    @Volatile private var contextDenial: String? = null
    @Volatile private var nullCurrent = false
    @Volatile private var nullSaved = false
    @Volatile private var delayComparison = false
    @Volatile private var originalDenial: String? = null
    @Volatile private var originalTarget: SourceRef? = null
    @Volatile private var originalGate: CountDownLatch? = null
    @Volatile private var savedListGate: CountDownLatch? = null
    @Volatile private var longOriginal = false
    private val originalChecks = java.util.concurrent.atomic.AtomicInteger(0)
    private val savedWrites = java.util.Collections.synchronizedList(mutableListOf<String>())
    private val savedQueries = java.util.Collections.synchronizedList(mutableListOf<String?>())
    private lateinit var access: RecordExplanationAccess
    private var originalRequests = java.util.Collections.synchronizedList(mutableListOf<String>())

    @Before fun before() {
        OfflineState.markOnline(); server.start()
        compose.activityRule.scenario.onActivity {
            it.setTurnScreenOn(true); it.setShowWhenLocked(true)
            it.window.addFlags(android.view.WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        }
    }
    @After fun after() { if (!stopped) server.shutdown(); cacheDir?.deleteRecursively(); OfflineState.markOnline() }
    /** DossierMD's own not-found: JSON, as every answer of its is. Only this withdraws or evicts anything
     *  (explanationAnswered); a bare or HTML 404 is a check that could not ask. */
    private fun notFound() = MockResponse().setResponseCode(404).setBody("{\"detail\":\"source_not_found\"}").addHeader("Content-Type", "application/json")
    private fun setup(id: String, viewer: Boolean = true, saved: Boolean = false, discoverCurrent: Boolean = true, queueJob: Boolean = false, contextChoices: Boolean = false, reconnectSaved: Boolean = false, trackedJob: Boolean = false, generatedFacts: Boolean = false, relatedFixture: String? = null, cacheLive: Boolean = false, questionFlow: Boolean = false, capabilityAvailable: Boolean = true, heldOriginalCheck: Boolean = false) {
        val fixture = InstrumentationRegistry.getInstrumentation().context.assets.open("record_explanations_v1.json").bufferedReader().use { JsonParser.parseString(it.readText()).asJsonObject }
        val item = fixture["cases"].asJsonArray.first { it.asJsonObject["id"].asString == id }.asJsonObject
        out = gson.fromJson(item["explanation"], ExplanationOut::class.java)
        if (relatedFixture != null) {
            val relatedOut = gson.fromJson(fixture["cases"].asJsonArray.first { it.asJsonObject["id"].asString == relatedFixture }.asJsonObject["explanation"], ExplanationOut::class.java)
            val related = relatedOut.result!!.sources.first()
            out = out.copy(result = out.result!!.copy(sources = listOf(out.result!!.sources.first(), related), statements = listOf(ExplanationStatement(listOf(related.blocks.first().id), ExplanationStatementSection.summary, "Selected related context."))))
        }
        preview = gson.fromJson(item["source_preview"], SourcePreviewOut::class.java)
        if (generatedFacts) out = out.copy(state = ExplanationOutState.ready, result = out.result!!.copy(mode = ExplanationResultMode.explanation, statements = listOf(ExplanationStatement(listOf(out.result!!.sources.first().blocks.first().id), ExplanationStatementSection.summary, "The selected source includes details."))))
        if (questionFlow) out = out.copy(result = out.result!!.copy(mode = ExplanationResultMode.explanation, statements = out.result!!.statements + (1..4).map { ExplanationStatement(out.result!!.sources.first().blocks.take(1).map { b -> b.id }, ExplanationStatementSection.questions, "Question $it for appointment?") }))
        val snapshot = out.result!!.sources.first(); family = snapshot.family_id; source = snapshot.source
        if (id == "source-conflict") preview = preview.copy(source = snapshot)
        if (preview.source != null) preview = preview.copy(latest_result_id = if (discoverCurrent) out.id else null)
        val pendingReads = java.util.concurrent.atomic.AtomicInteger(0)
        val contexts = fixture["cases"].asJsonArray.filter { it.asJsonObject["id"].asString in listOf("record-medication-basic", "record-note-other-member") }.map { gson.fromJson(it.asJsonObject["source_preview"], SourcePreviewOut::class.java) }
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                if (disconnected) return MockResponse().setSocketPolicy(SocketPolicy.NO_RESPONSE)
                val path = request.requestUrl!!.encodedPath
                if (denied && !path.endsWith("cache-status") && !path.endsWith("members")) return notFound()
                val base = "/families/$family"
                val target = originalTarget
                if (target != null && path == "$base/record-explanations/sources/${target.kind}/${target.id}") {
                    originalChecks.incrementAndGet()
                    originalGate?.await(3, TimeUnit.SECONDS)
                    val snapshot = out.result!!.sources.first { it.source == target }
                    if (originalDenial == "notFound") return notFound()
                    // A reverse proxy's page, not DossierMD's answer: the check could not ask.
                    if (originalDenial == "html404") return MockResponse().setResponseCode(404).setBody("<html>Not Found</html>").addHeader("Content-Type", "text/html")
                    val refreshed = when (originalDenial) {
                        "null" -> null
                        "member" -> snapshot.copy(member_id = "different-person")
                        else -> if (longOriginal) snapshot.copy(blocks = (1..40).map { snapshot.blocks.first().copy(id = "original-$it", text = "body: Original field $it", field_path = "/body") }) else snapshot
                    }
                    return MockResponse().setBody(gson.toJson(preview.copy(source = refreshed))).addHeader("Content-Type", "application/json")
                }
                val response: Any = when {
                    questionFlow && path == "$base/record-explanations/saved-questions" -> {
                        val cursor = request.requestUrl!!.queryParameter("cursor"); savedQueries.add(cursor)
                        savedListGate?.await(3, TimeUnit.SECONDS)
                        if (cursor == null) SavedQuestionsPage(emptyList(), "older-page") else if (nullSaved) SavedQuestionsPage(emptyList()) else SavedQuestionsPage(listOf(out.copy(id = "older-saved", result = out.result!!.copy(saved_question_indices = listOf(1)))))
                    }
                    questionFlow && path.endsWith("/saved-questions") && request.method == "PUT" -> {
                        val body = request.body.readUtf8(); savedWrites.add(body)
                        val indices = gson.fromJson(body, SavedQuestionsUpdate::class.java).indices
                        out = out.copy(result = out.result!!.copy(saved_question_indices = indices)); out
                    }
                    questionFlow && path == "$base/record-explanations/older-saved" -> out.copy(id = "older-saved", result = if (nullSaved) null else out.result!!.copy(saved_question_indices = listOf(1)))
                    path == "$base/record-explanations/cache-status" -> listOf(CacheStatusOut(out.id, CacheStatusOutStatus.discard))
                    path == "$base/record-explanations/comparison-result" -> { comparisonReads.incrementAndGet(); comparisonOut!! }
                    path == "$base/record-explanations/tracked-job" -> { trackedReads.incrementAndGet(); out.copy(id = "tracked-job", state = trackedState, reason = if (trackedState == ExplanationOutState.failed) ExplanationReason.model_context_limit else null, result = null) }
                    path.startsWith("$base/documents/") && !path.endsWith(source.id) -> { originalRequests.add(path); return MockResponse().setResponseCode(404) }
                    path == "$base/record-explanations/sources/${source.kind}/${source.id}" -> preview
                    out.result!!.sources.drop(1).any { path == "$base/record-explanations/sources/${it.source.kind}/${it.source.id}" } -> {
                        originalRequests.add(path)
                        val related = out.result!!.sources.first { path.endsWith(it.source.id) }
                        preview.copy(source = related.copy(blocks = listOf(related.blocks.first().copy(text = "Current related original field", field_path = "/body"))))
                    }
                    path == "$base/record-explanations/capability" -> CapabilityOut(available = capabilityAvailable)
                    path == "$base/record-explanations/${out.id}" && request.method == "GET" -> if (pendingReads.getAndDecrement() > 0) out.copy(state = ExplanationOutState.working, result = null) else if (nullCurrent) out.copy(state = ExplanationOutState.failed, result = null) else out
                    path == "$base/record-explanations" && request.method == "POST" -> { val body = request.body.readUtf8(); posted.add(body)
                        if (JsonParser.parseString(body).asJsonObject["comparison"]?.asBoolean == true) {
                            val sources = listOf(out.result!!.sources.first(), contexts.first().source!!)
                            val compared = out.copy(id = "comparison-result", state = ExplanationOutState.basic, result = out.result!!.copy(mode = ExplanationResultMode.basic, statements = emptyList(), sources = sources, comparison = buildRecordComparison(sources)))
                            comparisonOut = compared
                            if (delayComparison) return MockResponse().setBody(gson.toJson(compared)).addHeader("Content-Type", "application/json").setBodyDelay(700, TimeUnit.MILLISECONDS)
                            return MockResponse().setBody(gson.toJson(compared)).addHeader("Content-Type", "application/json")
                        }
                        if (trackedJob) out.copy(id = "tracked-job", state = ExplanationOutState.queued, result = null) else if (queueJob) { pendingReads.set(1); out.copy(state = ExplanationOutState.queued, result = null) } else out }
                    contextChoices && path == "$base/records" -> contexts.map { it.source!! }.map { RecordOut(it.source.id, it.member_id, it.record_type!!.name, title = it.title) }
                    contextChoices && path in listOf("$base/documents", "$base/lab-panels", "$base/supplements") -> emptyList<Any>()
                    contextChoices && contexts.any { path == "$base/record-explanations/sources/${it.source!!.source.kind}/${it.source.source.id}" } -> contexts.first { path.endsWith(it.source!!.source.id) }.let { if (contextDenial == "null") it.copy(source = null) else if (contextDenial == "member") it.copy(source = it.source!!.copy(member_id = "other-person")) else it }
                    path == "$base/members" -> listOf(MemberDto(snapshot.member_id, "Alex Fixture", is_self = false))
                    path == "$base/documents/${source.id}" -> { originalRequests.add(path); return MockResponse().setResponseCode(404) }
                    else -> { unexpected.add("${request.method} $path"); return MockResponse().setResponseCode(500) }
                }
                return MockResponse().setBody(gson.toJson(response)).addHeader("Content-Type", "application/json")
            }
        }
        val api = Retrofit.Builder().baseUrl(server.url("/"))
            .client(OkHttpClient.Builder().retryOnConnectionFailure(false).callTimeout(if (heldOriginalCheck) 5 else 1, TimeUnit.SECONDS).build())
            .addConverterFactory(GsonConverterFactory.create(AppGson)).build().create(ApiService::class.java)
        val vault = if (saved || reconnectSaved || cacheLive) {
            cacheDir = File(context.cacheDir, "explanation-test-${java.util.UUID.randomUUID()}")
            OfflineVault(cacheDir!!) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }.also { it.setActiveScope("user", family) }
        } else null
        repo = DossierMDRepository(api, TokenStore(context), HealthConnectManager(context), vault = vault)
        access = RecordExplanationAccess(api, vault)
        if (cacheLive) runBlocking { repo.readRecordExplanation(family, out.id) }
        if (reconnectSaved) { runBlocking { repo.readRecordExplanation(family, out.id) }; disconnected = true; OfflineState.markOffline(null) }
        if (saved) { runBlocking { repo.readRecordExplanation(family, out.id) }; server.shutdown(); stopped = true }
        val session = Session(Me("user", "fixture@example.invalid", "Signed-in fixture", units = emptyList()), family, "different-self", mapOf("record_explanations" to true), if (viewer) "viewer" else "member")
        compose.setContent { DossierMDTheme(mode = ThemeMode.LIGHT) { RecordExplanation(repo, session, source) {} } }
    }
    @Test fun guidedReaderStartsCollapsedWithHonestBasicHeading() {
        setup("record-medication-basic", viewer = false)
        waitFor("Original text and details")
        compose.onNodeWithText("A plain-language explanation isn’t available for this record yet.").assertExists()
        compose.onNodeWithText("Choose specific parts").assertExists()
        compose.onAllNodes(isToggleable()).assertCountEquals(0)
        compose.onNodeWithText("About this explanation").assertExists()
        assertTrue(originalRequests.isEmpty())
    }
    @Test fun explicitComparisonUsesBothSourcesWithoutModelAndShowsLimitations() {
        setup("record-condition-ready", viewer = false, contextChoices = true, capabilityAvailable = false)
        waitFor(out.result!!.statements.first().text)
        compose.onNodeWithText("Compare with an earlier record").performScrollTo().performClick()
        waitFor("Amoxicillin")
        compose.onNodeWithText("Robin's note").assertDoesNotExist()
        compose.onNodeWithText("Amoxicillin").performClick()
        compose.onNodeWithText("Compare selected records").performScrollTo().performClick()
        waitFor("Comparison with an earlier record")
        val body = JsonParser.parseString(posted.single()).asJsonObject
        assertTrue(body["comparison"].asBoolean); assertEquals("basic", body["mode"].asString)
        assertEquals(1, body["related_sources"].asJsonArray.size())
        assertTrue(body["block_ids"].asJsonArray.size() > preview.source!!.blocks.size)
        compose.onNodeWithText("What cannot be compared").assertExists()
    }
    @Test fun savedQuestionsConfirmRemoveAndFollowEmptyContinuation() {
        setup("record-condition-ready", viewer = false, questionFlow = true)
        waitFor("Question 1 for appointment?")
        compose.onAllNodesWithText("Save question").onFirst().performScrollTo().performClick()
        waitFor("Saved with this explanation")
        assertEquals("[1]", JsonParser.parseString(savedWrites.single()).asJsonObject["indices"].toString())
        compose.onNodeWithText("Remove saved question").performScrollTo().performClick()
        compose.waitUntil(10000) { savedWrites.size == 2 }
        assertEquals("[]", JsonParser.parseString(savedWrites.last()).asJsonObject["indices"].toString())
        compose.onNodeWithText("Saved appointment questions").performScrollTo().performClick()
        waitFor("No saved questions on this page.")
        compose.onNodeWithText("Load more saved questions").performScrollTo().performClick()
        waitFor("Open saved explanation")
        assertEquals(listOf(null, "older-page"), savedQueries.distinct())
        compose.onNodeWithText("Open saved explanation").performScrollTo().performClick()
        waitFor("Question 1 for appointment?")
    }
    @Test fun completedNullResultClearsItsOpenEvidence() {
        setup("record-condition-ready")
        waitFor(out.result!!.statements.first().text)
        val block = out.result!!.sources.flatMap { it.blocks }.first { it.id == out.result!!.statements.first().evidence_ids.first() }
        compose.onAllNodesWithContentDescription("View source ${explanationEvidenceNumbers(out.result!!)[block.id]} for ${block.label}").onFirst().performScrollTo().performClick()
        compose.onNodeWithText(block.text).assertExists()
        nullCurrent = true
        compose.runOnIdle { RecordExplanationsRefresh.bump() }
        compose.waitUntil(10000) { compose.onAllNodesWithText("Back to citation").fetchSemanticsNodes().isEmpty() }
        compose.onNodeWithText(block.text).assertDoesNotExist()
    }
    @Test fun savedListEvidenceSurvivesUnrelatedNullThenClearsWhenItsPageWithdraws() {
        setup("record-condition-ready", questionFlow = true)
        waitFor("Question 1 for appointment?")
        compose.onNodeWithText("Saved appointment questions").performScrollTo().performClick()
        waitFor("Load more saved questions")
        compose.onNodeWithText("Load more saved questions").performScrollTo().performClick()
        waitFor("Open saved explanation")
        val block = out.result!!.sources.first().blocks.first()
        compose.onAllNodesWithContentDescription("View source 1 for ${block.label}").onFirst().performScrollTo().performClick()
        nullCurrent = true
        compose.runOnIdle { RecordExplanationsRefresh.bump() }
        waitFor(block.text)
        nullSaved = true
        compose.runOnIdle { RecordExplanationsRefresh.bump() }
        compose.waitUntil(10000) { compose.onAllNodesWithText("Back to citation").fetchSemanticsNodes().isEmpty() }
        compose.onNodeWithText(block.text).assertDoesNotExist()
    }
    private fun deniedEditedComparator(reason: String) {
        setup("record-condition-ready", viewer = false, contextChoices = true)
        waitFor(out.result!!.statements.first().text)
        compose.onNodeWithText("Compare with an earlier record").performScrollTo().performClick(); waitFor("Amoxicillin")
        compose.onNodeWithText("Amoxicillin").performClick()
        compose.onNodeWithText("Choose comparison parts").performScrollTo().performClick()
        compose.onAllNodes(isToggleable()).onLast().performScrollTo().performClick()
        compose.onAllNodes(isToggleable()).onLast().performScrollTo().performClick()
        delayComparison = true
        compose.onNodeWithText("Compare selected records").performScrollTo().performClick()
        compose.waitUntil(10000) { posted.isNotEmpty() }
        contextDenial = reason
        compose.runOnIdle { RecordExplanationsRefresh.bump() }
        waitFor("The earlier record is no longer available.")
        Thread.sleep(900)
        compose.onNodeWithText("Comparison with an earlier record").assertDoesNotExist()
        compose.onNodeWithText("Compare selected records").assertDoesNotExist()
        assertEquals(0, comparisonReads.get())
    }
    @Test fun nullEditedComparatorAbortsLateComparison() = deniedEditedComparator("null")
    @Test fun reassignedEditedComparatorAbortsLateComparison() = deniedEditedComparator("member")

    @Test fun pendingComparisonSurvivesOriginalCheckAndReturn() {
        setup("record-condition-ready", viewer = false, contextChoices = true)
        waitFor(out.result!!.statements.first().text)
        compose.onNodeWithText("Compare with an earlier record").performScrollTo().performClick(); waitFor("Amoxicillin")
        compose.onNodeWithText("Amoxicillin").performClick()
        delayComparison = true
        compose.onNodeWithText("Compare selected records").performScrollTo().performClick()
        compose.waitUntil(10000) { posted.isNotEmpty() }
        compose.onNodeWithText("Original").performScrollTo().performClick()
        waitFor("Current record details")
        compose.onNodeWithText("Back to reader").performClick()
        waitFor("Comparison with an earlier record")
        assertEquals(1, comparisonReads.get())
    }
    @Test fun originalDocumentIsLazyAndFailedFileKeepsExtractedText() {
        setup("document-partial-ocr")
        waitFor("Original text and details")
        assertTrue(originalRequests.isEmpty())
        compose.onNodeWithText("Original").performScrollTo().performClick()
        waitFor("Original file unavailable. Try again.")
        compose.onNodeWithText("Read extracted text").assertExists()
        compose.onNode(hasText(out.result!!.sources.first().blocks.first().text) and hasAnyAncestor(hasTestTag("record-original"))).assertExists()
    }
    private fun openRefreshableOriginal(related: Boolean, long: Boolean = false) {
        setup("record-condition-ready", relatedFixture = if (related) "record-medication-basic" else null, heldOriginalCheck = true)
        waitFor(out.result!!.statements.first().text)
        val snapshot = out.result!!.sources[if (related) 1 else 0]
        originalTarget = snapshot.source; longOriginal = long
        if (related) {
            val block = snapshot.blocks.first()
            compose.onAllNodesWithContentDescription("View source ${explanationEvidenceNumbers(out.result!!)[block.id]} for ${block.label}").onFirst().performScrollTo().performClick()
            compose.onNodeWithText("Open original").performScrollTo().performClick()
        } else compose.onNodeWithText("Original").performScrollTo().performClick()
        waitFor("Current record details")
    }
    private fun withdrawOpenOriginal(related: Boolean, denial: String) {
        openRefreshableOriginal(related, long = true)
        compose.onNodeWithText("Original field 1").assertExists()
        val checks = originalChecks.get()
        originalDenial = denial
        compose.runOnIdle { RecordExplanationsRefresh.bump() }
        compose.waitUntil(10000) { originalChecks.get() > checks }
        // Wait for completed withdrawal, not just a temporary authorization mask.
        compose.waitUntil(10000) { compose.onAllNodesWithTag("record-original").fetchSemanticsNodes().isEmpty() }
        compose.onNodeWithText("Original field 1").assertDoesNotExist()
        compose.onNodeWithText("Back to citation").assertDoesNotExist()
    }
    @Test fun primaryOpenOriginalWithdrawsAfterRefreshNull() = withdrawOpenOriginal(false, "null")
    @Test fun relatedOpenOriginalWithdrawsAfterRefreshNull() = withdrawOpenOriginal(true, "null")
    @Test fun relatedOpenOriginalWithdrawsAfterRefreshWrongPerson() = withdrawOpenOriginal(true, "member")
    @Test fun relatedOpenOriginalWithdrawsAfterRefreshNotFound() = withdrawOpenOriginal(true, "notFound")
    /** A proxy's HTML 404 is not a denial: the Original stays open as a failed check, with the saved
     *  passages labelled for what they are and a Try again that re-checks. Robolectric copy:
     *  RecordExplanationReadStateTest.anOpenRelatedOriginalStaysOpenOnAProxysNotFoundWithTheSavedPassagesAndARetry. */
    @Test fun relatedOpenOriginalStaysOpenAfterProxyNotFound() {
        openRefreshableOriginal(true, long = true)
        val saved = out.result!!.sources[1].blocks.first()
        val checks = originalChecks.get()
        originalDenial = "html404"
        compose.runOnIdle { RecordExplanationsRefresh.bump() }
        compose.waitUntil(10000) { originalChecks.get() > checks }
        waitFor("Couldn't reach DossierMD. Check your connection and try again.")
        waitFor("Saved selected passages — not a current complete original")
        compose.onNodeWithTag("record-original").assertExists()
        compose.onNode(hasText(saved.text) and hasAnyAncestor(hasTestTag("record-original"))).assertExists()
        compose.onNodeWithText("Current record details").assertDoesNotExist()
        originalDenial = null
        compose.onNode(hasText("Try again") and hasAnyAncestor(hasTestTag("record-original"))).performClick()
        waitFor("Current record details")
        compose.onNodeWithText("Couldn't reach DossierMD. Check your connection and try again.").assertDoesNotExist()
    }
    @Test fun openOriginalWithdrawsWhenOwningResultIsNull() {
        openRefreshableOriginal(true, long = true)
        nullCurrent = true
        compose.runOnIdle { RecordExplanationsRefresh.bump() }
        compose.waitUntil(10000) { compose.onAllNodesWithTag("record-original").fetchSemanticsNodes().isEmpty() }
        compose.onNodeWithText("Original field 1").assertDoesNotExist()
    }
    private fun preserveOpenOriginal(related: Boolean) {
        openRefreshableOriginal(related, long = true)
        compose.onNodeWithText("Original field 40").performScrollTo().assertIsDisplayed()
        val position = compose.onNodeWithTag("record-original").fetchSemanticsNode().config[SemanticsProperties.VerticalScrollAxisRange].value()
        assertTrue(position > 0)
        val checks = originalChecks.get()
        val gate = CountDownLatch(1); originalGate = gate
        compose.runOnIdle { RecordExplanationsRefresh.bump() }
        compose.waitUntil(10000) { originalChecks.get() > checks }
        try {
            compose.onNodeWithText("Checking original access…").assertExists()
            compose.onNodeWithText("Original field 40").assertDoesNotExist()
            compose.onNodeWithTag("record-original").assertExists()
        } finally { originalGate = null; gate.countDown() }
        waitFor("Original field 40")
        compose.onNodeWithText("Original field 40").assertIsDisplayed()
        val returned = compose.onNodeWithTag("record-original").fetchSemanticsNode().config[SemanticsProperties.VerticalScrollAxisRange].value()
        assertEquals(position, returned, 1f)
        compose.onNodeWithText("Back to reader").performScrollTo().performClick()
        if (related) compose.onNodeWithText("Back to citation").assertExists()
        else compose.onNodeWithText(out.result!!.statements.first().text).assertExists()
    }
    @Test fun primaryOriginalMasksPendingRefreshAndPreservesPosition() = preserveOpenOriginal(false)
    @Test fun relatedOriginalMasksPendingRefreshAndPreservesPosition() = preserveOpenOriginal(true)
    @Test fun comparisonKeepsEachCoverageLimitAlongsideChronologyReason() {
        val fixture = InstrumentationRegistry.getInstrumentation().context.assets.open("record_explanations_v1.json").bufferedReader().use { JsonParser.parseString(it.readText()).asJsonObject }
        val initial = gson.fromJson(fixture["cases"].asJsonArray.first { it.asJsonObject["id"].asString == "document-partial-ocr" }.asJsonObject["explanation"], ExplanationOut::class.java)
        val current = initial.result!!.sources.first().copy(occurred_on = "2026-01-01")
        val earlierRef = current.source.copy(id = "earlier-document")
        val earlier = current.copy(source = earlierRef, blocks = current.blocks.map { it.copy(id = "earlier-${it.id}", source = earlierRef) }, coverage = current.coverage.copy(pages_read = 1, pages_total = 5, warnings = listOf("Earlier pages unreadable")))
        val sources = listOf(current, earlier)
        val comparison = buildRecordComparison(sources)
        assertEquals(ComparisonReason.chronology_equal, comparison.items.first().reason)
        val compared = initial.copy(result = initial.result!!.copy(sources = sources, comparison = comparison))
        compose.setContent { DossierMDTheme(mode = ThemeMode.LIGHT) { Column(Modifier.verticalScroll(rememberScrollState())) { ExplanationContent(compared, false, false, mutableMapOf(), { _, _, _ -> }, { _, _, _ -> }) } } }
        compose.onNodeWithText(comparisonReasonText(ComparisonReason.chronology_equal)).assertExists()
        compose.onNodeWithText("3 of 8 pages read", substring = true).assertExists()
        compose.onNodeWithText("1 of 5 pages read", substring = true).assertExists()
        compose.onNodeWithText("Earlier pages unreadable", substring = true).assertExists()
        compose.onNodeWithText("Pages 4–8 did not contain readable text.", substring = true).assertExists()
        compose.onAllNodesWithText("Extracted text was truncated", substring = true).assertCountEquals(2)
        compose.onNodeWithText("Extraction method:", substring = true).assertDoesNotExist()
        compose.onNodeWithText("About this explanation").performScrollTo().performClick()
        compose.onAllNodesWithText("Extraction method:", substring = true).assertCountEquals(2)
    }
    @Test fun generatedClaimsPrecedeOptionalSourceDetailsAndCompleteCoverage() {
        val fixture = InstrumentationRegistry.getInstrumentation().context.assets.open("record_explanations_v1.json").bufferedReader().use { JsonParser.parseString(it.readText()).asJsonObject }
        val initial = gson.fromJson(fixture["cases"].asJsonArray[0].asJsonObject["explanation"], ExplanationOut::class.java)
        val source = initial.result!!.sources.first().copy(coverage = SourceCoverage(scope = SourceCoverageScope.structured_record, completeness = SourceCoverageCompleteness.complete))
        val generated = initial.copy(result = initial.result!!.copy(mode = ExplanationResultMode.explanation, sources = listOf(source), terms = emptyList(), statements = listOf(ExplanationStatement(listOf(source.blocks.first().id), ExplanationStatementSection.summary, "Primary recorded claim."))))
        compose.setContent { DossierMDTheme(mode = ThemeMode.LIGHT) { Column(Modifier.verticalScroll(rememberScrollState())) { ExplanationContent(generated, false, false, mutableMapOf(), { _, _, _ -> }, { _, _, _ -> }) } } }
        val claim = compose.onNodeWithText("Primary recorded claim.").fetchSemanticsNode().positionInRoot.y
        assertTrue(claim < compose.onNodeWithText("Selected source details").fetchSemanticsNode().positionInRoot.y)
        assertTrue(claim < compose.onNodeWithText("Complete structured record").fetchSemanticsNode().positionInRoot.y)
    }
    @Test fun numberedCitationsWrapWithinPhoneWidth() {
        val fixture = InstrumentationRegistry.getInstrumentation().context.assets.open("record_explanations_v1.json").bufferedReader().use { JsonParser.parseString(it.readText()).asJsonObject }
        val initial = gson.fromJson(fixture["cases"].asJsonArray[0].asJsonObject["explanation"], ExplanationOut::class.java)
        val source = initial.result!!.sources.first()
        val blocks = (1..12).map { source.blocks.first().copy(id = "citation-$it", label = "Field $it") }
        val value = initial.copy(result = initial.result.copy(sources = listOf(source.copy(blocks = blocks))))
        compose.setContent { DossierMDTheme(mode = ThemeMode.LIGHT) { Box(Modifier.width(220.dp)) {
            ExplanationCitations(value, blocks.map { it.id }, "wrapping", mutableMapOf()) { _, _, _ -> }
        } } }
        compose.onNodeWithText("[12]").assertIsDisplayed()
    }
    @Test fun historicalSavedListEvidenceIsRecheckedAfterLaunchArtifactLosesResult() {
        setup("nullable-source-historical", questionFlow = true)
        waitFor("View saved historical explanation")
        compose.onNodeWithText("View saved historical explanation").performScrollTo().performClick()
        waitFor("Saved appointment questions")
        compose.onNodeWithText("Saved appointment questions").performScrollTo().performClick()
        waitFor("Load more saved questions")
        compose.onNodeWithText("Load more saved questions").performScrollTo().performClick(); waitFor("Open saved explanation")
        val block = out.result!!.sources.first().blocks.first()
        compose.onAllNodesWithContentDescription("View source 1 for ${block.label}").onFirst().performScrollTo().performClick()
        nullCurrent = true
        compose.runOnIdle { RecordExplanationsRefresh.bump() }
        waitFor(block.text)
        nullSaved = true
        compose.runOnIdle { RecordExplanationsRefresh.bump() }
        compose.waitUntil(10000) { compose.onAllNodesWithText("Back to citation").fetchSemanticsNodes().isEmpty() }
        compose.onNodeWithText(block.text).assertDoesNotExist()
    }
    @Test fun historicalOriginalRestoresPositionAfterOverlappingSavedChecks() {
        setup("nullable-source-historical", questionFlow = true, heldOriginalCheck = true)
        // Preserve valid evidence identity while making this authorized saved passage long enough to scroll.
        val snapshot = out.result!!.sources.first()
        val longBlock = snapshot.blocks.first().copy(text = (1..100).joinToString("\n") { "Saved original line $it" })
        out = out.copy(result = out.result!!.copy(sources = listOf(snapshot.copy(blocks = listOf(longBlock)))))
        waitFor("View saved historical explanation")
        compose.onNodeWithText("View saved historical explanation").performScrollTo().performClick()
        waitFor("Saved appointment questions")
        compose.onNodeWithText("Saved appointment questions").performScrollTo().performClick()
        waitFor("Load more saved questions")
        compose.onNodeWithText("Load more saved questions").performScrollTo().performClick(); waitFor("Open saved explanation")
        compose.onAllNodesWithContentDescription("View source 1 for ${longBlock.label}").onFirst().performScrollTo().performClick()
        compose.onNodeWithText("Open original").performScrollTo().performClick()
        waitFor("Saved selected passages — not a current complete original")
        compose.onNodeWithTag("record-original").performTouchInput { swipeUp() }
        val position = compose.onNodeWithTag("record-original").fetchSemanticsNode().config[SemanticsProperties.VerticalScrollAxisRange].value()
        assertTrue(position > 0)
        val gate = CountDownLatch(1); savedListGate = gate
        var requests = savedQueries.size
        compose.runOnIdle { RecordExplanationsRefresh.bump() }
        compose.waitUntil(10000) { savedQueries.size > requests }
        try {
            compose.onNodeWithText("Checking original access…").assertExists()
            compose.onNodeWithText(longBlock.text).assertDoesNotExist()
            compose.onNodeWithTag("record-original").assertExists()
            // A second request key arrives after the hidden content has already clamped the scroll.
            requests = savedQueries.size
            compose.runOnIdle { RecordExplanationsRefresh.bump() }
            compose.waitUntil(10000) { savedQueries.size > requests }
            compose.onNodeWithText("Checking original access…").assertExists()
            compose.onNodeWithText(longBlock.text).assertDoesNotExist()
        } finally { savedListGate = null; gate.countDown() }
        waitFor("Saved selected passages — not a current complete original")
        val returned = compose.onNodeWithTag("record-original").fetchSemanticsNode().config[SemanticsProperties.VerticalScrollAxisRange].value()
        assertEquals(position, returned, 1f)
        compose.onNodeWithText("Back to reader").performScrollTo().performClick()
        compose.onNodeWithText("Back to citation").assertExists()
    }
    @Test fun historicalSavedOriginalSurvivesUnrelatedNullThenWithdrawsWithOwner() {
        setup("nullable-source-historical", questionFlow = true)
        waitFor("View saved historical explanation")
        compose.onNodeWithText("View saved historical explanation").performScrollTo().performClick()
        waitFor("Saved appointment questions")
        compose.onNodeWithText("Saved appointment questions").performScrollTo().performClick()
        waitFor("Load more saved questions")
        compose.onNodeWithText("Load more saved questions").performScrollTo().performClick(); waitFor("Open saved explanation")
        val block = out.result!!.sources.first().blocks.first()
        compose.onAllNodesWithContentDescription("View source 1 for ${block.label}").onFirst().performScrollTo().performClick()
        compose.onNodeWithText("Open original").performScrollTo().performClick()
        waitFor("Saved selected passages — not a current complete original")
        nullCurrent = true
        compose.runOnIdle { RecordExplanationsRefresh.bump() }
        waitFor("Saved selected passages — not a current complete original")
        compose.runOnIdle { RecordExplanationsRefresh.bump() }
        waitFor("Saved selected passages — not a current complete original")
        compose.onNode(hasText(block.text) and hasAnyAncestor(hasTestTag("record-original"))).assertExists()
        nullSaved = true
        compose.runOnIdle { RecordExplanationsRefresh.bump() }
        compose.waitUntil(10000) { compose.onAllNodesWithTag("record-original").fetchSemanticsNodes().isEmpty() }
        compose.onNodeWithText("Back to citation").assertDoesNotExist()
    }
    @Test fun mountedColdSavedReconnectRestoresLiveRead() {
        setup("record-condition-ready", reconnectSaved = true)
        waitFor(SAVED_EXPLANATION_BANNER)
        disconnected = false
        compose.runOnIdle { OfflineState.markOnline() }
        compose.waitUntil(10000) { compose.onAllNodesWithText(SAVED_EXPLANATION_BANNER).fetchSemanticsNodes().isEmpty() }
        waitFor(out.result!!.statements.first().text)
        compose.onNodeWithText("Reread").performScrollTo().assertIsEnabled()
    }
    @Test fun mountedCacheDiscardClearsEvidenceWithoutSourceEvent() {
        setup("record-condition-ready", reconnectSaved = true)
        waitFor(SAVED_EXPLANATION_BANNER)
        val block = out.result!!.sources.flatMap { it.blocks }.first { it.id == out.result!!.statements.first().evidence_ids.first() }
        compose.onAllNodesWithContentDescription("View source ${explanationEvidenceNumbers(out.result!!)[block.id]} for ${block.label}").onFirst().performScrollTo().performClick()
        compose.onNodeWithText(block.text).assertExists()
        disconnected = false; denied = true
        runBlocking { access.revalidate() }
        compose.runOnIdle { OfflineState.markOnline() }
        compose.waitUntil(10000) { compose.onAllNodesWithText(block.text).fetchSemanticsNodes().isEmpty() }
        compose.onNodeWithText(out.result!!.statements.first().text).assertDoesNotExist()
        compose.onNodeWithText(SAVED_EXPLANATION_BANNER).assertDoesNotExist()
    }
    @Test fun submittedJobSurvivesRealtimeWithOlderSavedResult() {
        trackedState = ExplanationOutState.queued
        setup("record-condition-ready", viewer = false, trackedJob = true)
        waitFor(out.result!!.statements.first().text)
        compose.onNodeWithText("Generate an updated explanation").performScrollTo().performClick()
        waitFor("Queued")
        trackedState = ExplanationOutState.working
        compose.runOnIdle { RecordExplanationsRefresh.bump() }
        waitFor("Preparing explanation…")
        trackedState = ExplanationOutState.failed
        compose.runOnIdle { RecordExplanationsRefresh.bump() }
        waitFor(explanationReasonCopy(ExplanationReason.model_context_limit))
        compose.onNodeWithText(out.result!!.statements.first().text).assertDoesNotExist()
        val terminalReads = trackedReads.get()
        Thread.sleep(2200)
        assertEquals(terminalReads, trackedReads.get())
    }
    @Test fun trackedJobCannotFallBackToOlderSavedResultOnDisconnect() {
        setup("record-condition-ready", viewer = false, trackedJob = true, cacheLive = true)
        waitFor(out.result!!.statements.first().text)
        compose.onNodeWithText("Generate an updated explanation").performScrollTo().performClick()
        waitFor("Preparing explanation…")
        server.shutdown(); stopped = true
        compose.runOnIdle { OfflineState.markOffline(null) }
        Thread.sleep(1500)
        compose.onNodeWithText(out.result!!.statements.first().text).assertDoesNotExist()
        compose.onNodeWithText(SAVED_EXPLANATION_BANNER).assertDoesNotExist()
    }
    @Test fun generatedMedicationRetainsSelectedExactFacts() {
        setup("record-medication-basic", generatedFacts = true)
        waitFor("Selected source details")
        compose.onNodeWithText("Selected source details").performScrollTo().performClick()
        out.result!!.sources.flatMap { it.blocks }.flatMap { selectedExplanationFacts(it.source.kind, it) }.forEach { (_, value) ->
            compose.onAllNodesWithText(value).onFirst().assertExists()
        }
    }
    @Test fun generatedLabRetainsZeroNullTextUnitAndFlags() {
        setup("lab-panel-ready", generatedFacts = true)
        waitFor("Selected source details")
        compose.onNodeWithText("Selected source details").performScrollTo().performClick()
        out.result!!.sources.flatMap { it.blocks }.flatMap { selectedExplanationFacts(it.source.kind, it) }.forEach { (_, value) -> compose.onAllNodesWithText(value).onFirst().assertExists() }
    }
    private fun relatedStructuredOriginal(fixture: String) {
        setup("source-conflict", relatedFixture = fixture)
        val snapshot = out.result!!.sources.last(); val block = snapshot.blocks.first()
        waitFor("Selected related context.")
        compose.onAllNodesWithContentDescription("View source ${explanationEvidenceNumbers(out.result!!)[block.id]} for ${block.label}").onFirst().performScrollTo().performClick()
        compose.onNodeWithText(snapshot.title).assertExists()
        compose.onNodeWithText("Open original").performScrollTo().performClick()
        waitFor("Current related original field")
        assertEquals(listOf("/families/$family/record-explanations/sources/${snapshot.source.kind}/${snapshot.source.id}"), originalRequests)
        compose.onNodeWithText("Back to reader").performClick()
        compose.onNodeWithText(block.text).assertExists()
    }
    @Test fun relatedRecordOriginal() = relatedStructuredOriginal("record-medication-basic")
    @Test fun relatedLabOriginal() = relatedStructuredOriginal("lab-panel-ready")
    @Test fun relatedRegimenOriginal() = relatedStructuredOriginal("regimen-medication")
    @Test fun relatedCitationOpensExactRelatedDocumentAndReturns() {
        setup("source-conflict")
        val snapshot = out.result!!.sources.last()
        val block = snapshot.blocks.first()
        waitFor(out.result!!.statements.first().text)
        compose.onAllNodesWithContentDescription("View source ${explanationEvidenceNumbers(out.result!!)[block.id]} for ${block.label}").onFirst().performScrollTo().performClick()
        compose.onNodeWithText(snapshot.title).assertExists()
        compose.onNodeWithText("Open original").performScrollTo().performClick()
        waitFor("Original file unavailable. Try again.")
        assertEquals(listOf("/families/$family/record-explanations/sources/document/${snapshot.source.id}", "/families/$family/documents/${snapshot.source.id}"), originalRequests)
        compose.onNodeWithText("Back to reader").performClick()
        compose.onNodeWithText(block.text).assertExists()
    }
    private fun capture(name: String) {
        compose.waitForIdle()
        InstrumentationRegistry.getInstrumentation().uiAutomation.waitForIdle(250, 3000)
        val file = File(context.getExternalFilesDir(null), "record-explanation-tests/$name.png")
        file.parentFile!!.mkdirs()
        file.outputStream().use { InstrumentationRegistry.getInstrumentation().uiAutomation.takeScreenshot().compress(android.graphics.Bitmap.CompressFormat.PNG, 100, it) }
    }
    private fun waitFor(text: String) { compose.waitUntil(10000) { compose.onAllNodesWithText(text).fetchSemanticsNodes().isNotEmpty() } }

    @Test fun viewerReadsOtherPersonAndCitationReturnsAfterTabSwitch() {
        setup("record-condition-ready")
        val statement = out.result!!.statements.first()
        waitFor(statement.text)
        waitFor("Alex Fixture")
        compose.onNodeWithText("Alex Fixture").assertExists()
        capture("ready")
        compose.onNodeWithText("Explain").assertDoesNotExist()
        compose.onNodeWithText("Delete explanation").assertDoesNotExist()
        val id = statement.evidence_ids.first()
        val block = out.result!!.sources.flatMap { it.blocks }.first { it.id == id }
        val citation = "View source ${explanationEvidenceNumbers(out.result!!)[block.id]} for ${block.label}"
        compose.onAllNodesWithContentDescription(citation).onFirst().performScrollTo().performClick()
        compose.onNodeWithText(block.text).assertExists()
        capture("evidence")
        compose.onNodeWithText("Open original").performClick()
        compose.onNodeWithText("Back to reader").performClick()
        compose.onNodeWithText(block.text).assertExists()
        compose.onNodeWithText("Back to citation").performClick()
        compose.waitUntil(3000) { compose.onAllNodes(hasContentDescription(citation) and isFocused()).fetchSemanticsNodes().isNotEmpty() }
        compose.onAllNodesWithContentDescription(citation).onFirst().assertIsFocused()
        assertTrue(unexpected.toString(), unexpected.isEmpty())
    }
    @Test fun editorExplicitBasicUsesSelectedPrimaryAndRequiresIt() {
        setup("record-medication-basic", viewer = false, discoverCurrent = false)
        waitFor("View original text and details")
        compose.onNodeWithText("View original text and details").performScrollTo().performClick()
        compose.waitUntil(10000) { posted.isNotEmpty() }
        val body = JsonParser.parseString(posted.single()).asJsonObject
        assertEquals("basic", body["mode"].asString)
        assertTrue(body["block_ids"].asJsonArray.size() > 0)
        waitFor("Original text and details")
        capture("basic")
        compose.onNodeWithText("Choose specific parts").performScrollTo().performClick()
        val toggles = compose.onAllNodes(isToggleable())
        repeat(toggles.fetchSemanticsNodes().size) { index -> toggles[index].performScrollTo().performClick() }
        compose.onNodeWithText("View original text and details").performScrollTo().assertIsNotEnabled()
        compose.onNodeWithText("Generate an updated explanation").assertIsNotEnabled()
        assertTrue(unexpected.toString(), unexpected.isEmpty())
    }
    @Test fun editorPollsQueuedJobAndReauthorizesBeforeDisplayingResult() {
        setup("record-condition-ready", viewer = false, discoverCurrent = false, queueJob = true)
        waitFor("Explain")
        compose.waitUntil(3000) { compose.onAllNodes(hasText("Explain") and isEnabled()).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText("Explain").performScrollTo().performClick()
        waitFor("Preparing explanation…")
        waitFor(out.result!!.statements.first().text)
        assertEquals("auto", JsonParser.parseString(posted.single()).asJsonObject["mode"].asString)
        assertTrue(unexpected.toString(), unexpected.isEmpty())
    }
    @Test fun relatedContextIsExplicitSamePersonAndCannotReplacePrimarySelection() {
        setup("record-condition-ready", viewer = false, discoverCurrent = false, contextChoices = true)
        waitFor("Add related records")
        compose.onNodeWithText("Add related records").performScrollTo().performClick()
        waitFor("Amoxicillin")
        compose.onNodeWithText("Robin's note").assertDoesNotExist()
        compose.onNodeWithText("Amoxicillin").performClick()
        waitFor("Remove context: Amoxicillin")
        // Context is selected, but deselecting every primary block must disable generation.
        compose.onNodeWithText("Choose specific parts").performScrollTo().performClick()
        val primaryCount = preview.source!!.blocks.size
        repeat(primaryCount) { index -> compose.onAllNodes(isToggleable())[index].performScrollTo().performClick() }
        compose.onNodeWithText("View original text and details").performScrollTo().assertIsNotEnabled()
        compose.onNodeWithText("Explain").assertIsNotEnabled()
        assertTrue(unexpected.toString(), unexpected.isEmpty())
    }
    @Test fun partialDocumentShowsIndependentCoverageAndTabs() {
        setup("document-partial-ocr")
        waitFor(if (out.result!!.mode == ExplanationResultMode.basic) "Original text and details" else out.result!!.statements.first().text)
        compose.onNodeWithText("Selected passages only", substring = true).assertExists()
        compose.onNodeWithText("3 of 8 pages read", substring = true).assertExists()
        compose.onNodeWithText("Partial extraction", substring = true).assertDoesNotExist()
        compose.onNodeWithText("Original").performClick()
        waitFor("Original file unavailable. Try again.")
        compose.onNodeWithText("Retry original file").assertIsEnabled()
        assertTrue(unexpected.toString(), unexpected.isEmpty())
    }
    @Test fun labAndAllSelectedDetailsRemainReadable() {
        setup("lab-panel-ready")
        waitFor(if (out.result!!.mode == ExplanationResultMode.basic) "Original text and details" else out.result!!.statements.first().text)
        compose.onNodeWithText(out.result!!.sources.first().title).assertExists()
        assertTrue(unexpected.toString(), unexpected.isEmpty())
    }
    @Test fun regimenSourceReadsAndHistoricalDiscoveryDoesNotGenerate() {
        setup("regimen-supplement")
        waitFor(if (out.result!!.mode == ExplanationResultMode.basic) "Original text and details" else out.result!!.statements.first().text)
        compose.onNodeWithText(out.result!!.sources.first().title).assertExists()
        assertTrue(unexpected.toString(), unexpected.isEmpty())
    }
    @Test fun nullableManifestCanOpenLabelledHistoricalRead() {
        setup("nullable-source-historical")
        waitFor("View saved historical explanation")
        compose.onNodeWithText("View saved historical explanation").performScrollTo().performClick()
        waitFor("Saved historical explanation — current record not verified")
        compose.onNodeWithText("Explain").assertDoesNotExist()
        assertTrue(unexpected.toString(), unexpected.isEmpty())
    }
    @Test fun coldSavedSourceShowsExactOfflineLabelAndDisablesDeletion() {
        setup("record-condition-ready", viewer = false, saved = true)
        waitFor(SAVED_EXPLANATION_BANNER)
        capture("saved-offline")
        compose.onNodeWithText("Delete explanation").performScrollTo().assertIsNotEnabled()
        compose.onNodeWithText("Explain").assertDoesNotExist()
        compose.onNodeWithText("Add related records").assertDoesNotExist()
        compose.onNodeWithText("Original").performClick()
        compose.onNodeWithText("Saved selected passages — not a current complete original").assertExists()
    }
}
