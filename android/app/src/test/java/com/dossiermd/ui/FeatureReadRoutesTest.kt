package com.dossiermd.ui

import androidx.compose.runtime.Composable
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.FlagResolution
import com.dossiermd.data.Session
import com.dossiermd.ui.design.sectionReadError
import com.dossiermd.ui.theme.ThemeMode
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** Real readers and shell routes, never predicate-only substitutes. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class FeatureReadRoutesTest {
    @get:Rule val compose = createComposeRule()
    @get:Rule val cleanup = SessionHarnessCleanupRule()
    @get:Rule val tmp = org.junit.rules.TemporaryFolder()
    private val base = "families/$FAMILY_ID"
    private val enabled = testSession(featureFlags = TEST_FEATURE_FLAGS + ("email_in" to true), onboarding = mapOf("welcome" to "done", "records" to "done", "allergies" to "done"), format = AccountFormatPreferences(country = "GB", timezone = "Europe/London"))
    private val current = mutableStateOf(enabled.copy(flagResolution = FlagResolution.PENDING))
    private lateinit var api: FakeApi
    private val member = """{"id":"mem-1","display_name":"Synthetic patient","is_self":true,"birth_date":"1970-01-01","sex":"female"}"""
    private val document = """{"id":"doc-1","member_id":"mem-1","filename":"Synthetic.pdf","content_type":"application/pdf","document_type":"lab","size_bytes":10,"linked_record_ids":[],"tags":[],"exclude_from_processing":false,"scan_status":"clean"}"""

    @Test fun sameScopeProfileReceiptKeepsConfirmedAvailability() {
        api.on("$base/documents/doc-1/lab-extract", """{"member_id":"mem-1","panel_type_guess":"custom","collected_on":"2026-10-16","candidates":[{"analyte":"haemoglobin","analyte_label":"Haemoglobin","value":135,"unit":"g/L","label":"Haemoglobin","context":"Haemoglobin 135 g/L","source":"regex","confidence":1.0}]}""")
        api.on("me", com.google.gson.Gson().toJson(enabled.me))
            .on("feature-flags", com.google.gson.Gson().toJson(enabled.featureFlags))
        val repo = api.repository()
        val vm = compose.loggedInTestViewModel(repo, enabled)
        compose.publishTestSession(vm, enabled.copy(sessionEpoch = repo.tokens.displayGeneration()))
        compose.renderScreen {
            val session = (vm.auth as AuthState.LoggedIn).session
            ParseDocumentScreen(repo, session, "doc-1")
        }
        compose.awaitText("Review 1 lab result")
        compose.onNodeWithText("Review 1 lab result").performClick()
        compose.awaitText("Save results")
        compose.onNode(hasSetTextAction() and hasText("Value", substring = true)).performTextReplacement("144")
        compose.runOnIdle {
            vm.applyProfileUpdate(enabled.me.copy(display_name = "Changed name"),
                repo.tokens.displayGeneration(), repo.tokens.currentFormatRevision())
            val current = (vm.auth as AuthState.LoggedIn).session
            Assert.assertEquals(FlagResolution.RESOLVED, current.flagResolution)
            Assert.assertEquals(enabled.featureFlags, current.featureFlags)
        }
        compose.onNodeWithText("144").assertExists()
        compose.onNodeWithText("Save results").assertExists()
    }

    @Test fun featureLoadRefreshRetainsSuccessAndUnrelatedFlagsKeepOwner() {
        val refresh = mutableStateOf(0)
        val release = kotlinx.coroutines.CompletableDeferred<String>()
        current.value = enabled
        var first: FeatureReadOwner? = null
        var latest: FeatureReadOwner? = null
        compose.renderScreen {
            val owner = rememberFeatureReadOwner(current.value, listOf("documents"))
            androidx.compose.runtime.SideEffect { latest = owner; if (first == null) first = owner }
            val value = featureLoad(current.value, listOf("documents"), refresh.value, identity = "document") {
                if (refresh.value == 0) "Confirmed document" else release.await()
            }.value
            androidx.compose.material3.Text(value?.getOrNull() ?: "Waiting")
        }
        compose.awaitText("Confirmed document")
        compose.runOnIdle { refresh.value++ }
        compose.waitForIdle()
        compose.onNodeWithText("Confirmed document").assertExists()
        advance(enabled.copy(featureFlags = enabled.featureFlags + ("genetics" to false), featureFlagsError = true))
        Assert.assertSame(first, latest)
        compose.onNodeWithText("Confirmed document").assertExists()
        compose.runOnIdle { release.complete("Refreshed document") }
        compose.awaitText("Refreshed document")
        // Confirmed optional reads can refresh after an error; only new live work waits.
        compose.runOnIdle { refresh.value++ }
        compose.awaitText("Refreshed document")
    }

    @Test fun featureLoadCannotShowPreviousPersonsValueWhileNewIdentityLoads() {
        val person = mutableStateOf("person-a")
        val release = kotlinx.coroutines.CompletableDeferred<String>()
        current.value = enabled
        compose.renderScreen {
            val value = featureLoad(current.value, listOf("labs"), person.value) {
                if (person.value == "person-a") "First person's result" else release.await()
            }.value
            androidx.compose.material3.Text(value?.getOrNull() ?: "Waiting for this person")
        }
        compose.awaitText("First person's result")
        compose.runOnIdle { person.value = "person-b" }
        compose.awaitText("Waiting for this person")
        compose.onAllNodesWithText("First person's result").assertCountEquals(0)
        compose.runOnIdle { release.complete("Second person's result") }
        compose.awaitText("Second person's result")
    }

    @Test fun coreRecordsReadAfterInitialFlagError() {
        current.value = enabled.copy(flagResolution = FlagResolution.ERROR)
        val repo = api.repository()
        compose.renderScreen { AllergiesScreen(repo, current.value) }
        compose.waitUntilShowing(10_000) { count("$base/records") > 0 }
    }

    @Test fun unflaggedPersonRouteIsReachableWithoutFlags() {
        current.value = enabled.copy(flagResolution = FlagResolution.ERROR)
        val vm = testViewModel(api.repository())
        compose.renderScreen { MainShell(vm, AuthState.LoggedIn(current.value), foregroundServices = false, initialDestination = "person/mem-1") }
        compose.awaitText("Synthetic patient")
        compose.onAllNodesWithText("Page availability").assertCountEquals(0)
    }

    @Test fun hiddenHereditarySectionIsAbsentOnPersonProfile() {
        current.value = enabled.copy(me = enabled.me.copy(hidden_features = listOf("family_history")))
        val vm = testViewModel(api.repository())
        compose.renderScreen { PersonScreen(vm, current.value, "mem-1", {}) }
        compose.awaitText("Profile")
        compose.onNodeWithText("Profile").performClick()
        compose.waitForIdle()
        compose.onAllNodesWithText("Hereditary risk").assertCountEquals(0)
        Assert.assertEquals(0, count("$base/members/mem-1/hereditary-risk"))
        advance(enabled)
        compose.awaitText("Hereditary risk")
    }

    @Test fun documentsOffConcealsExtractionRouteInsteadOfLoadingForever() {
        current.value = enabled.copy(featureFlags = enabled.featureFlags + ("documents" to false))
        val vm = testViewModel(api.repository())
        compose.renderScreen { MainShell(vm, AuthState.LoggedIn(current.value), foregroundServices = false, initialDestination = "extract/doc-1") }
        compose.waitForIdle()
        Assert.assertEquals(0, count("$base/documents/doc-1"))
        compose.onAllNodesWithText("Review document").assertCountEquals(0)
    }

    @Test fun availabilityErrorKeepsLabDraftBlocksNewSaveAndRetryReenablesIt() {
        val repo = api.repository()
        current.value = enabled
        var retries = 0
        compose.renderScreen {
            androidx.compose.runtime.CompositionLocalProvider(LocalFeatureAvailabilityRetry provides {
                retries++; current.value = enabled
            }) {
                PersistedLabPanelDialog(repo, FAMILY_ID, "mem-1", null, onDismiss = {}, onSaved = {},
                    seed = LabPanelSeed("custom", "Synthetic panel", "2026-10-16", "doc-1", listOf(
                        com.dossiermd.data.ExtractedLabResult("haemoglobin", "Haemoglobin", 13.4, "g/dL"))), session = current.value)
            }
        }
        compose.awaitText("Save results")
        compose.onNode(hasSetTextAction() and hasText("Value", substring = true)).performTextReplacement("14")
        advance(enabled.copy(featureFlagsError = true))
        compose.onNodeWithText("14").assertExists()
        compose.onNodeWithText("Couldn't check whether this page is available. Try again.").assertExists()
        compose.onNodeWithText("Save results").assertIsNotEnabled()
        assertNoWrites()
        compose.onNodeWithText("Try again").performClick()
        compose.waitForIdle()
        Assert.assertEquals(1, retries)
        compose.onNodeWithText("Save results").assertIsEnabled()
        compose.onNodeWithText("14").assertExists()
    }

    @Test fun admittedLabSavePublishesThroughAvailabilityError() {
        val repo = api.repository()
        current.value = enabled
        val entered = java.util.concurrent.CountDownLatch(1)
        val release = java.util.concurrent.CountDownLatch(1)
        var saved = false
        api.onMethodResponse("$base/lab-panels", "POST") {
            entered.countDown(); release.await(10, java.util.concurrent.TimeUnit.SECONDS)
            okhttp3.mockwebserver.MockResponse().setHeader("Content-Type", "application/json").setBody(
                """{"id":"panel-1","member_id":"mem-1","panel_type":"custom","panel_name":"Synthetic panel","collected_on":"2026-10-16","results":[]}""")
        }
        compose.renderScreen {
            PersistedLabPanelDialog(repo, FAMILY_ID, "mem-1", null, onDismiss = {}, onSaved = { saved = true },
                seed = LabPanelSeed("custom", "Synthetic panel", "2026-10-16", null, listOf(
                    com.dossiermd.data.ExtractedLabResult("haemoglobin", "Haemoglobin", 13.4, "g/dL"))), session = current.value)
        }
        compose.awaitText("Save results")
        compose.onNodeWithText("Save results").performClick()
        try {
            compose.waitUntilShowing(10_000) { entered.count == 0L }
            advance(enabled.copy(featureFlagsError = true))
            release.countDown()
            compose.waitUntilShowing(10_000) { saved }
        } finally { release.countDown() }
    }

    @Test fun personLabDialogClosesOnRevocationAndRetainedSaveCannotWrite() {
        current.value = enabled
        val vm = testViewModel(api.repository())
        compose.renderScreen { PersonScreen(vm, current.value, "mem-1", {}) }
        compose.awaitText("Labs")
        compose.onNodeWithText("Labs").performClick()
        compose.awaitText("Add lab panel")
        compose.onNodeWithText("Add lab panel").performClick()
        compose.awaitText("Save results")
        compose.onNode(hasSetTextAction() and hasText("Analyte name")).performTextReplacement("Synthetic analyte")
        compose.onNode(hasSetTextAction() and hasText("Value", substring = true)).performTextReplacement("13")
        val save = compose.onNodeWithText("Save results").fetchSemanticsNode().retainedOnClick()
        advance(enabled.copy(featureFlags = enabled.featureFlags + ("labs" to false)))
        compose.onAllNodesWithText("Save results").assertCountEquals(0)
        compose.runOnIdle { save() }
        compose.waitForIdle()
        assertNoWrites()
        advance(enabled)
        compose.runOnIdle { save() }
        compose.waitForIdle()
        assertNoWrites()
    }

    @Test fun pendingDocumentRefreshKeepsScanPollingBackoff() {
        current.value = enabled
        api.on("$base/documents/doc-1", document.replace("clean", "pending"))
        // The manual clock is virtual but the fake server answers in real time. Moving the clock while
        // a read is still in flight can run that read past the app's 20 s read deadline (the 25 s jump
        // below did), failing it and stopping the very polling this test checks. So each step first
        // waits until no call is in flight, i.e. the previous read has been answered.
        val inFlight = java.util.concurrent.atomic.AtomicInteger()
        val client = okhttp3.OkHttpClient.Builder().eventListener(object : okhttp3.EventListener() {
            override fun callStart(call: okhttp3.Call) { inFlight.incrementAndGet() }
            override fun callEnd(call: okhttp3.Call) { inFlight.decrementAndGet() }
            override fun callFailed(call: okhttp3.Call, ioe: java.io.IOException) { inFlight.decrementAndGet() }
        }).build()
        fun settle() {
            compose.waitUntilShowing(10_000) { inFlight.get() == 0 }
            compose.waitForIdle()
        }
        val vm = testViewModel(api.repository(client = client))
        compose.renderScreen { MainShell(vm, AuthState.LoggedIn(current.value), foregroundServices = false, initialDestination = "document/doc-1") }
        compose.waitUntilShowing(10_000) { count("$base/documents/doc-1") == 1 }
        settle()
        repeat(24) { tick ->
            compose.mainClock.advanceTimeBy(5_000)
            compose.waitUntilShowing(10_000) { count("$base/documents/doc-1") == tick + 2 }
            settle()
        }
        compose.mainClock.advanceTimeBy(5_000)
        compose.waitForIdle()
        Assert.assertEquals(25, count("$base/documents/doc-1"))
        compose.mainClock.advanceTimeBy(25_000)
        compose.waitUntilShowing(10_000) { count("$base/documents/doc-1") == 26 }
        settle()
        Assert.assertEquals(26, count("$base/documents/doc-1"))
    }

    @Before fun setup() {
        ActivePerson.memberId = "mem-1"
        PendingNav.route = null
        OfflineState.markOnline()
        api = FakeApi().strict().on("$base/members", "[$member]").on("$base/members/mem-1", member)
            .on("$base/records", "[]").on("$base/events", "[]")
            .on("$base/notifications", "[]").on("$base/usage", "{}")
            .on("$base/documents", "[$document]").on("$base/documents/doc-1", document)
            .on("$base/collections", "[]").on("$base/lab-panels", "[]")
            .on("$base/lab-catalog", """{"analytes":[],"panels":[]}""")
            .on("$base/family-history", """{"entries":[]}""")
            .on("$base/members/mem-1/hereditary-risk", "[]")
            .on("$base/members/mem-1/biological-age", """{"detail":"not computable"}""", 404)
            .on("$base/genetic-variants", "[]")
            .on("$base/condition-catalog", """{"concepts":[]}""")
            .on("$base/documents/doc-1/extract", """{"member_id":"mem-1","candidates":[]}""")
            .on("$base/documents/doc-1/lab-extract", """{"member_id":"mem-1","candidates":[]}""")
            .on("$base/relationships", "[]").on("$base/measurements", "[]")
            .on("$base/metric-ranges", "[]").on("$base/supplements", "[]")
            .on("$base/sleep-entries", "[]").on("$base/cycle-logs", "[]")
            .on("$base/pregnancies", "[]").on("$base/cycle-preference", "{}", 404)
            .on("$base/food-entries", "[]").on("$base/nutrition-goal", "{}", 404)
            .on("$base/workout-sessions", "[]").on("$base/workout-goal", "{}", 404)
            .on("$base/care-providers", "[]").on("$base/lifestyle", "{}", 404)
            .on("$base/weight-goal", "{}", 404).on("$base/social-history", "{}", 404)
            .on("$base/member-hubs", "[]").on("$base/members/mem-1/hubs", "[]")
            .on("$base/doses", "[]").on("$base/immunizations", "[]")
            .on("$base/episodes", "[]").on("$base/hubs", "[]")
            .on("$base/inbox/counts", """{"ready":0,"held":0,"failed":0,"paused":0}""")
            .on("$base/tree", """{"root_member_id":"mem-1","nodes":[],"edges":[]}""")
            .on("$base/tree/connected", """{"root_logical_id":"mem-1","nodes":[],"edges":[],"units":[]}""")
            .on("$base/members/mem-1/social-history", "{}", 404)
            .on("$base/members/mem-1/weight-goal", "{}", 404)
            .on("support/tickets", "[]")
            // Reads Today and the person page now make on every render.
            .on("$base/supplement-intakes", "[]").on("$base/treatment-cycles", "[]")
            .on("$base/intake-submissions", "[]").on("$base/newborn-logs", "[]")
            .on("me/inbound-address", """{"enabled":false,"consent_required":true,"consent_current":false,"setup_available":false}""")
            .onSummaryPolicies(FAMILY_ID) { _, _ -> null }
            .withEmptyAssessments()
    }
    @After fun teardown() {
        try { api.assertNoUnmatchedRequests() } finally { api.stop() }
        ActivePerson.memberId = null
        PendingNav.route = null
        OfflineState.markOnline()
    }
    private fun states(flag: String) = listOf(
        enabled.copy(flagResolution = FlagResolution.PENDING),
        enabled.copy(flagResolution = FlagResolution.ERROR),
        enabled.copy(featureFlags = enabled.featureFlags + (flag to false)),
        enabled.copy(me = enabled.me.copy(hidden_features = listOf(flag))),
        enabled,
    )
    private fun count(path: String) = api.requests.count { it == "GET $path" }
    private fun assertNoWrites() = Assert.assertTrue(api.requests.none { !it.startsWith("GET ") })
    private fun render(content: @Composable (Session) -> Unit) {
        compose.renderScreen(widthDp = 390) { androidx.compose.runtime.key(current.value) { content(current.value) } }
    }
    private fun advance(session: Session) {
        compose.runOnIdle { current.value = session }
        compose.mainClock.advanceTimeBy(350)
        compose.waitForIdle()
    }
    private fun matrix(flag: String, path: String, assertBlocked: () -> Unit = {}, content: @Composable (Session) -> Unit) {
        render(content)
        for (blocked in states(flag).dropLast(1)) {
            advance(blocked)
            Assert.assertEquals(0, count(path))
            assertBlocked()
        }
        advance(enabled)
        compose.waitUntilShowing(10_000) { count(path) == 1 }
        compose.waitForIdle()
        Assert.assertEquals(1, count(path))
        Assert.assertTrue(api.requestUrls.filter { it.substringBefore('?').endsWith(path) }
            .all { it.contains("families/$FAMILY_ID/") })
        if (path.endsWith("/genetic-variants")) {
            Assert.assertTrue(api.requestUrls.filter { it.substringBefore('?').endsWith(path) }
                .all { it.contains("member_id=mem-1") })
        }
        assertNoWrites()
    }
    @Test fun biologicalAgeLeafWaitsForResolvedVisibleLabs() {
        val repo = api.repository()
        matrix("labs", "$base/members/mem-1/biological-age") {
            BiologicalAgeCard(repo, it, "mem-1")
        }
        compose.onAllNodesWithText("Biological age").assertCountEquals(0)
    }
    @Test fun biologicalAgeResolvedEstimateRendersBeforeRetirement() {
        val path = "$base/members/mem-1/biological-age"
        api.on(path, """{"phenotypic_age":68,"chronological_age":56,"age_delta":12,"headline":"Synthetic estimate","contributors":[]}""")
        val repo = api.repository()
        current.value = enabled
        render { BiologicalAgeCard(repo, it, "mem-1") }
        compose.awaitText("Biological age")
        compose.onNodeWithText("68").assertExists()
        Assert.assertEquals(1, count(path))
        advance(enabled.copy(featureFlags = enabled.featureFlags + ("labs" to false)))
        compose.onAllNodesWithText("Biological age").assertCountEquals(0)
        compose.onAllNodesWithText("68").assertCountEquals(0)
        Assert.assertEquals(1, count(path))
    }
    @Test fun biologicalAgeLeafAndPersonRespectReadiness() {
        val vm = testViewModel(api.repository())
        render { MainShell(vm, AuthState.LoggedIn(it), foregroundServices = false, initialDestination = "person/mem-1") }
        for (blocked in states("labs").dropLast(1)) {
            advance(blocked)
            Assert.assertEquals(0, count("$base/members/mem-1/biological-age"))
        }
        advance(enabled)
        compose.awaitText("Labs")
        compose.onNodeWithText("Labs", useUnmergedTree = true).performClick()
        compose.waitUntilShowing(10_000) { count("$base/members/mem-1/biological-age") == 1 }
        compose.onAllNodesWithText("Biological age").assertCountEquals(0)
        assertNoWrites()
    }
    @Test fun personHereditaryRiskRespectsReadiness() {
        api.on("$base/members/mem-1/hereditary-risk", """[{"title":"Synthetic familial condition","relative_name":"Synthetic relative","degree":1}]""")
        val vm = testViewModel(api.repository())
        render { PersonScreen(vm, it, "mem-1", {}) }
        for (state in states("family_history")) {
            advance(state)
            compose.awaitText("Profile")
            compose.onNodeWithText("Profile").performClick()
            compose.waitForIdle()
            if (state == enabled) compose.waitUntilShowing(10_000) { count("$base/members/mem-1/hereditary-risk") == 1 }
            else {
                Assert.assertEquals(0, count("$base/members/mem-1/hereditary-risk"))
                compose.onAllNodesWithText("Synthetic familial condition").assertCountEquals(0)
            }
        }
        compose.awaitText("Synthetic familial condition")
        assertNoWrites()
    }
    @Test fun screeningHereditaryRiskRespectsReadiness() {
        val repo = api.repository()
        api.on("$base/members/mem-1/hereditary-risk", """[{"title":"colorectal cancer","degree":1}]""")
        matrix("family_history", "$base/members/mem-1/hereditary-risk", assertBlocked = {
            compose.onAllNodesWithText("Bowel cancer screening").assertCountEquals(0)
        }) { ScreeningScreen(repo, it, "mem-1") }
        compose.awaitText("Bowel cancer screening")
        compose.onNodeWithText("Bowel cancer screening").performClick()
        compose.awaitText("A first-degree relative has a related condition — guidelines often suggest starting earlier; discuss timing with your doctor.")
    }
    @Test fun familyHistoryAndTreeAnnotationsRespectReadiness() {
        val repo = api.repository()
        api.on("$base/family-history", "{}", 503)
        matrix("family_history", "$base/family-history") { FamilyHistoryScreen(repo, it) }
        compose.awaitText(sectionReadError("the hereditary conditions in this family"))
        api.on("$base/family-history", """{"entries":[{"shared_id":"shared-1","record_type":"condition","title":"Synthetic shared condition","degree":1}]}""")
        compose.onAllNodesWithText("Try again").onFirst().performClick()
        compose.waitUntilShowing(10_000) { count("$base/family-history") == 2 }
        compose.awaitText("Synthetic shared condition")
        advance(enabled.copy(me = enabled.me.copy(hidden_features = listOf("family_history"))))
        compose.onAllNodesWithText("Synthetic shared condition").assertCountEquals(0)
    }
    @Test fun treeAnnotationsRespectReadiness() {
        val repo = api.repository()
        api.on("$base/tree", """{"root_member_id":"mem-1","nodes":[],"edges":[]}""")
        api.on("$base/tree/connected", """{"root_logical_id":"mem-1","nodes":[],"edges":[],"units":[]}""")
        val vm = testViewModel(repo)
        matrix("family_history", "$base/family-history") { TreeScreen(vm, it, {}) }
    }
    @Test fun recordCatalogueWaitsForResolutionWithoutOptionalPaywall() {
        val repo = api.repository()
        render { AddRecordDialog("mem-1", repo, FAMILY_ID, {}, {}, session = it,
            defaultTitle = "asthma", defaultOccurredOn = "2026-10-16", allowedTypes = listOf("condition")) }
        for (blocked in states("labs").take(1)) {
            advance(blocked)
            Assert.assertEquals(0, count("$base/condition-catalog"))
        }
        for (allowed in states("labs").drop(1)) {
            val before = count("$base/condition-catalog")
            advance(allowed)
            compose.waitUntilShowing(10_000) { count("$base/condition-catalog") > before }
            Assert.assertTrue(api.requestUrls.last { it.contains("/condition-catalog") }.contains("q=asthma"))
        }
        assertNoWrites()
    }
    private fun catalogueHost(host: String) {
        val repo = api.repository()
        val vm = testViewModel(repo)
        render { session ->
            when (host) {
                "person" -> PersonScreen(vm, session, "mem-1", {})
                "history" -> MedicalHistoryScreen(vm, session, "mem-1")
                else -> AllergiesScreen(repo, session, "mem-1")
            }
        }
        for ((index, state) in states("labs").withIndex()) {
            advance(state)
            if (index == 0 && host != "person") {
                Assert.assertEquals(0, count("$base/condition-catalog"))
                continue
            }
            val add = when (host) {
                "person" -> {
                    compose.awaitText("Profile")
                    compose.onNodeWithText("Profile").performClick()
                    "Add allergy / intolerance"
                }
                "history" -> "Add a record"
                else -> "Add allergy or intolerance"
            }
            compose.awaitText(add)
            // The person page is a long scrolling column and, while flags are pending, its allergy
            // button sits below the viewport; a click injected at an off-screen node reaches nothing.
            if (host == "person") compose.onNodeWithText(add).performScrollTo()
            compose.onNodeWithText(add).performClick()
            compose.onNode(hasSetTextAction() and hasText("Title")).performTextReplacement("asthma")
            compose.mainClock.advanceTimeBy(350)
            compose.waitForIdle()
            if (index == 0) Assert.assertEquals(0, count("$base/condition-catalog"))
            else compose.waitUntilShowing(10_000) { count("$base/condition-catalog") == index }
        }
        Assert.assertTrue(api.requestUrls.filter { it.contains("/condition-catalog") }
            .all { it.contains("q=asthma") && it.contains("category=" + if (host == "history") "Condition" else "Allergy") })
        assertNoWrites()
    }
    @Test fun catalogueThroughPersonKeepsCoreAuthority() = catalogueHost("person")
    @Test fun catalogueThroughMedicalHistoryKeepsCoreAuthority() = catalogueHost("history")
    @Test fun catalogueThroughAllergiesKeepsCoreAuthority() = catalogueHost("allergy")
    @Test fun compactGeneticsReadinessFailureAndActualRetry() {
        val repo = api.repository()
        api.on("$base/genetic-variants", "{}", 503)
        matrix("genetics", "$base/genetic-variants") { GeneticsPersonSection(repo, it, "mem-1") }
        compose.awaitText("Couldn't load genetics information")
        api.on("$base/genetic-variants", "[]")
        compose.onNodeWithText("Try again").performClick()
        compose.waitUntilShowing(10_000) { count("$base/genetic-variants") == 2 }
        compose.onAllNodesWithText("Couldn't load genetics information").assertCountEquals(0)
    }
    @Test fun compactGenetics404IsAFailedReadWithRetry() {
        val repo = api.repository()
        api.on("$base/genetic-variants", """{"detail":"unavailable"}""", 404)
        current.value = enabled
        render { GeneticsPersonSection(repo, it, "mem-1") }
        compose.awaitText("Couldn't load genetics information")
        compose.onNodeWithText("Try again").assertExists()
        Assert.assertEquals(1, count("$base/genetic-variants"))
        Assert.assertEquals(enabled, current.value)
        assertNoWrites()
    }
    private fun shellMatrix(flag: String, path: String, destination: String) {
        val vm = testViewModel(api.repository())
        matrix(flag, path) { MainShell(vm, AuthState.LoggedIn(it), foregroundServices = false, initialDestination = destination) }
    }
    @Test fun documentListsRespectReadiness() = shellMatrix("documents", "$base/documents", "documents")
    @Test fun documentDetailsRespectReadiness() = shellMatrix("documents", "$base/documents/doc-1", "document/doc-1")
    @Test fun collectionDetailsRespectReadiness() {
        api.on("$base/collections/collection-1", """{"id":"collection-1","member_id":"mem-1","name":"Synthetic series","document_type":"imaging","documents":[],"scan_status":"clean"}""")
        shellMatrix("documents", "$base/collections/collection-1", "collection/collection-1")
    }
    @Test fun labsCatalogueRespectReadiness() = shellMatrix("labs", "$base/lab-catalog", "labs/mem-1")
    @Test fun geneticsRouteRespectsReadiness() = shellMatrix("genetics", "$base/genetic-variants", "genetics")
    @Test fun historyRouteRespectsReadiness() = shellMatrix("family_history", "$base/family-history", "history")
    @Test fun heldBiologicalEstimateCannotPublishAfterHidingOrFamilySwitch() {
        val entered = java.util.concurrent.CountDownLatch(1)
        val release = java.util.concurrent.CountDownLatch(1)
        api.onMethodResponse("$base/members/mem-1/biological-age", "GET") {
            entered.countDown()
            release.await(10, java.util.concurrent.TimeUnit.SECONDS)
            okhttp3.mockwebserver.MockResponse().setHeader("Content-Type", "application/json")
                .setBody("""{"phenotypic_age":99,"chronological_age":56,"age_delta":43,"headline":"Retired estimate","contributors":[]}""")
        }
        val repo = api.repository()
        current.value = enabled
        render { BiologicalAgeCard(repo, it, "mem-1") }
        try {
            compose.waitUntilShowing(10_000) { entered.count == 0L }
            advance(enabled.copy(me = enabled.me.copy(hidden_features = listOf("labs"))))
            advance(enabled.copy(activeFamilyId = "family-b", flagResolution = FlagResolution.PENDING))
            release.countDown()
            compose.waitForIdle()
            compose.onAllNodesWithText("Biological age").assertCountEquals(0)
            compose.onAllNodesWithText("99").assertCountEquals(0)
            Assert.assertTrue(api.requests.none { it.contains("family-b/members/mem-1/biological-age") })
        } finally { release.countDown() }
    }
    @Test fun extractionWaitsForMetadataAndResolvedOffKeepsManualEntry() {
        val vm = testViewModel(api.repository())
        render { MainShell(vm, AuthState.LoggedIn(it), foregroundServices = false, initialDestination = "extract/doc-1") }
        for (state in states("lab_extraction").take(2)) {
            advance(state)
            compose.onNodeWithText(if (state.flagResolution == FlagResolution.ERROR) "Page availability couldn't be checked." else "Checking page availability").assertExists()
            Assert.assertTrue(api.requests.none { it.startsWith("POST ") })
        }
        advance(enabled.copy(featureFlags = enabled.featureFlags + ("lab_extraction" to false)))
        compose.awaitText("Add lab results by hand")
        compose.onNodeWithText("Add lab results by hand").performClick()
        compose.awaitText("Save results")
        Assert.assertTrue(api.requests.none { it.endsWith("/extract") || it.endsWith("/lab-extract") })
        assertNoWrites()
    }
    @Test fun extractionDeepLinkUsesSelectedMetadataOutsideThePickerList() {
        api.on("$base/documents", "[]")
        val repo = api.repository()
        current.value = enabled
        render { ParseDocumentScreen(repo, it, "doc-1") }

        compose.awaitText("What we read off it")
        compose.waitUntilShowing(10_000) { api.requests.count { it == "POST $base/documents/doc-1/lab-extract" } == 1 }
        Assert.assertEquals(1, count("$base/documents/doc-1"))
        Assert.assertEquals(1, api.requests.count { it == "POST $base/documents/doc-1/extract" })
        Assert.assertTrue(api.requests.none { it == "POST $base/measurements" || it == "POST $base/lab-panels" })
    }
    @Test fun extractionRejectsMetadataForAnotherDocument() {
        assertMismatchedSelectedMetadataBlocked(extractionEnabled = true)
    }
    @Test fun extractionOffRejectsAnotherDocumentsManualWorkflow() {
        assertMismatchedSelectedMetadataBlocked(extractionEnabled = false)
    }
    private fun assertMismatchedSelectedMetadataBlocked(extractionEnabled: Boolean) {
        api.on("$base/documents/doc-1", document.replace("\"id\":\"doc-1\"", "\"id\":\"doc-other\""))
        val repo = api.repository()
        current.value = enabled.copy(featureFlags = enabled.featureFlags + ("lab_extraction" to extractionEnabled))
        render { ParseDocumentScreen(repo, it, "doc-1") }

        compose.awaitText("This document couldn't be loaded. Try again.")
        compose.onAllNodesWithText("Add lab results by hand").assertCountEquals(0)
        compose.onAllNodesWithText("Save results").assertCountEquals(0)
        Assert.assertEquals(0, count("$base/lab-catalog"))
        Assert.assertTrue(api.requests.none { it.endsWith("/extract") || it.endsWith("/lab-extract") })
        assertNoWrites()
    }
    @Test fun sameDocumentMemberReassignmentRetiresTheDraftAndItsImportCallback() {
        api.on("$base/documents/doc-1/extract", """{"member_id":"mem-1","text_preview":"","candidates":[{"metric_type":"weight","value":99,"unit":"kg","label":"Previous person's reading","context":"","measured_at":"2026-10-16T12:00:00Z","source":"regex","confidence":1}]}""")
        val repo = api.repository()
        current.value = enabled
        render { ParseDocumentScreen(repo, it, "doc-1") }
        compose.awaitText("Previous person's reading")
        compose.onNode(hasSetTextAction() and hasText("Value", substring = true)).performScrollTo().performTextReplacement("88")
        val retiredImport = compose.onNodeWithText("Import 1 reading").fetchSemanticsNode().retainedOnClick()
        compose.waitUntilShowing(10_000) { api.requests.count { it == "POST $base/documents/doc-1/lab-extract" } == 1 }

        api.on("$base/documents/doc-1", document.replace("\"member_id\":\"mem-1\"", "\"member_id\":\"mem-2\""))
            .on("$base/documents/doc-1/extract", """{"member_id":"mem-2","text_preview":"","candidates":[{"metric_type":"weight","value":72,"unit":"kg","label":"Reassigned person's reading","context":"","measured_at":"2026-10-16T12:00:00Z","source":"regex","confidence":1}]}""")
            .on("$base/documents/doc-1/lab-extract", """{"member_id":"mem-2","candidates":[]}""")
        compose.runOnIdle { OfflineState.markOffline(null); OfflineState.markOnline() }
        compose.awaitText("Reassigned person's reading")
        compose.onAllNodesWithText("Previous person's reading").assertCountEquals(0)
        compose.onAllNodesWithText("88").assertCountEquals(0)
        compose.onNodeWithText("72").assertExists()
        Assert.assertEquals(2, api.requests.count { it == "POST $base/documents/doc-1/extract" })
        // Linked panels are read family-wide by document, so a reassignment never narrows the read to one person.
        Assert.assertTrue(api.requestUrls.any { it.contains("/lab-panels?") })
        Assert.assertTrue(api.requestUrls.filter { it.contains("/lab-panels?") }.none { it.contains("member_id=") })

        compose.runOnIdle { retiredImport() }
        compose.waitForIdle()
        Assert.assertTrue(api.requests.none { it == "POST $base/measurements" || it == "POST $base/lab-panels" || it == "PATCH $base/documents/doc-1" })
    }
    @Test fun extractionOffPrivateDocumentHasNoManualSourceWorkflow() {
        api.on("$base/documents/doc-1", document.replace("\"exclude_from_processing\":false", "\"exclude_from_processing\":true"))
        val vm = testViewModel(api.repository())
        current.value = enabled.copy(featureFlags = enabled.featureFlags + ("lab_extraction" to false))
        render { MainShell(vm, AuthState.LoggedIn(it), foregroundServices = false, initialDestination = "extract/doc-1") }
        compose.waitUntilShowing(10_000) { count("$base/documents/doc-1") == 1 }
        compose.waitForIdle()
        compose.onAllNodesWithText("Add lab results by hand").assertCountEquals(0)
        compose.onAllNodesWithText("Save results").assertCountEquals(0)
        Assert.assertEquals(0, count("$base/lab-catalog"))
        Assert.assertTrue(api.requests.none { it.endsWith("/extract") || it.endsWith("/lab-extract") })
        assertNoWrites()
    }
    @Test fun viewerExtractionPreviewsWithoutWrites() {
        val vm = testViewModel(api.repository())
        current.value = enabled.copy(role = "viewer")
        render { MainShell(vm, AuthState.LoggedIn(it), foregroundServices = false, initialDestination = "extract/doc-1") }
        compose.waitUntilShowing(10_000) { api.requests.count { it == "POST $base/documents/doc-1/extract" } == 1 }
        compose.waitUntilShowing(10_000) { api.requests.count { it == "POST $base/documents/doc-1/lab-extract" } == 1 }
        compose.onAllNodesWithText("Save results").assertCountEquals(0)
        Assert.assertTrue(api.requests.none { it == "POST $base/measurements" || it == "POST $base/lab-panels" })
    }
    @Test fun heldExtractionCannotRestoreRowsAfterRetirementAndReenable() {
        val entered = java.util.concurrent.CountDownLatch(1)
        val release = java.util.concurrent.CountDownLatch(1)
        val previews = java.util.concurrent.atomic.AtomicInteger()
        api.onMethodResponse("$base/documents/doc-1/extract", "POST") {
            val first = previews.incrementAndGet() == 1
            if (first) { entered.countDown(); release.await(10, java.util.concurrent.TimeUnit.SECONDS) }
            okhttp3.mockwebserver.MockResponse().setHeader("Content-Type", "application/json").setBody(
                if (first) """{"member_id":"mem-1","text_preview":"Retired clinical text","candidates":[{"metric_type":"weight","value":99,"unit":"kg","label":"Retired measurement","context":"Retired clinical text","source":"regex","confidence":1}]}"""
                else """{"member_id":"mem-1","candidates":[]}""",
            )
        }
        val repo = api.repository()
        current.value = enabled
        render { ParseDocumentScreen(repo, it, "doc-1") }
        try {
            compose.waitUntilShowing(10_000) { entered.count == 0L }
            advance(enabled.copy(featureFlags = enabled.featureFlags + ("lab_extraction" to false)))
            compose.awaitText("Add lab results by hand")
            advance(enabled)
            compose.waitUntilShowing(10_000) { previews.get() == 2 }
            release.countDown()
            compose.waitForIdle()
            compose.onAllNodesWithText("Retired clinical text").assertCountEquals(0)
            compose.onAllNodesWithText("Retired measurement").assertCountEquals(0)
            Assert.assertTrue(api.requests.none { it == "POST $base/measurements" || it == "POST $base/lab-panels" })
        } finally { release.countDown() }
    }
    @Test fun directManualPanelSaveRefusesLabsOffAndViewer() {
        val repo = api.repository()
        current.value = enabled
        compose.renderScreen {
            PersistedLabPanelDialog(repo, FAMILY_ID, "mem-1", null, onDismiss = {}, onSaved = {},
                seed = LabPanelSeed("custom", "Synthetic panel", "2026-10-16", "doc-1", listOf(
                    com.dossiermd.data.ExtractedLabResult("haemoglobin", "Haemoglobin", 13.4, "g/dL"),
                )), session = current.value)
        }
        compose.awaitText("Save results")
        // Retiring the feature (or the role) removes the dialog, so a click has nothing to land on: drive the
        // handler the dialog had, as a stale callback would (the sibling test above does the same).
        val save = compose.onNodeWithText("Save results").fetchSemanticsNode().retainedOnClick()
        compose.runOnIdle { current.value = enabled.copy(featureFlags = enabled.featureFlags + ("labs" to false)) }
        compose.waitForIdle()
        compose.onAllNodesWithText("Save results").assertCountEquals(0)
        compose.runOnIdle { save() }
        compose.waitForIdle()
        compose.runOnIdle { current.value = enabled.copy(role = "viewer") }
        compose.waitForIdle()
        compose.runOnIdle { save() }
        compose.waitForIdle()
        Assert.assertTrue(api.requests.none { it == "POST $base/lab-panels" })
    }
    @Test fun retiredManualSaveCannotFollowSameMemberDocumentSwitch() {
        current.value = enabled
        val repo = api.repository()
        val documentId = mutableStateOf("doc-a")
        var savedDocument: String? = null
        api.onMethod("$base/lab-panels", "POST", """{"id":"panel-b","member_id":"mem-1","document_id":"doc-b","panel_type":"custom","panel_name":"Synthetic panel","collected_on":"2026-10-16","results":[]}""")
        compose.renderScreen {
            PersistedLabPanelDialog(repo, FAMILY_ID, "mem-1", null, onDismiss = {}, onSaved = { savedDocument = it.document_id },
                seed = LabPanelSeed("custom", "Synthetic panel", "2026-10-16", documentId.value, listOf(
                    com.dossiermd.data.ExtractedLabResult("haemoglobin", "Haemoglobin", 13.4, "g/dL"),
                )), session = current.value)
        }
        compose.awaitText("Save results")
        val retiredSave = compose.onNodeWithText("Save results").fetchSemanticsNode().retainedOnClick()
        compose.runOnIdle { documentId.value = "doc-b" }
        compose.waitForIdle()
        compose.runOnIdle { retiredSave() }
        compose.waitForIdle()
        val beforeFlagFlip = compose.onNodeWithText("Save results").fetchSemanticsNode().retainedOnClick()
        compose.runOnIdle { current.value = enabled.copy(featureFlags = enabled.featureFlags + ("labs" to false)) }
        compose.waitForIdle()
        compose.runOnIdle { current.value = enabled }
        compose.waitForIdle()
        compose.runOnIdle { beforeFlagFlip() }
        compose.waitForIdle()
        Assert.assertTrue(api.requests.none { it == "POST $base/lab-panels" })
        compose.onNodeWithText("Save results").performClick()
        compose.waitUntilShowing(10_000) { savedDocument == "doc-b" }
        Assert.assertEquals(1, api.requests.count { it == "POST $base/lab-panels" })
        Assert.assertTrue(api.requestBodies.single { it.first == "POST" && it.second == "$base/lab-panels" }.third.contains("\"document_id\":\"doc-b\""))
    }
    @Test fun historicalOfflineFlagsNeverStartExtraction() {
        val repo = api.repository()
        current.value = enabled.copy(featureFlagsLive = false)
        render { ParseDocumentScreen(repo, it, "doc-1") }
        compose.waitForIdle()
        Assert.assertTrue(api.requests.none { it.endsWith("/extract") || it.endsWith("/lab-extract") })
    }
    private fun heldReaderRetires(
        flag: String, path: String, staleBody: String, emptyBody: String, staleText: String,
        prepare: () -> Unit = {}, content: @Composable (com.dossiermd.data.DossierMDRepository, Session) -> Unit,
    ) {
        val entered = java.util.concurrent.CountDownLatch(1)
        val release = java.util.concurrent.CountDownLatch(1)
        val reads = java.util.concurrent.atomic.AtomicInteger()
        api.onMethodResponse(path, "GET") {
            val first = reads.incrementAndGet() == 1
            if (first) { entered.countDown(); release.await(10, java.util.concurrent.TimeUnit.SECONDS) }
            okhttp3.mockwebserver.MockResponse().setHeader("Content-Type", "application/json").setBody(if (first) staleBody else emptyBody)
        }
        val repo = api.repository()
        current.value = enabled
        render { content(repo, it) }
        try {
            prepare()
            compose.waitUntilShowing(10_000) { entered.count == 0L }
            advance(if (path.endsWith("/condition-catalog")) enabled.copy(flagResolution = FlagResolution.PENDING)
                else enabled.copy(me = enabled.me.copy(hidden_features = listOf(flag))))
            advance(enabled)
            prepare()
            compose.waitUntilShowing(10_000) { reads.get() == 2 }
            release.countDown()
            compose.waitForIdle()
            compose.onAllNodesWithText(staleText, substring = true).assertCountEquals(0)
        } finally { release.countDown() }
    }
    @Test fun personHereditaryHeldResponseCannotPublishAfterVisibilityRetirement() {
        val vm = testViewModel(api.repository())
        heldReaderRetires("family_history", "$base/members/mem-1/hereditary-risk",
            """[{"title":"Retired familial condition","degree":1}]""", "[]", "Retired familial condition",
            prepare = { compose.awaitText("Profile"); compose.onNodeWithText("Profile").performClick() },
        ) { _, session -> PersonScreen(vm, session, "mem-1", {}) }
    }
    @Test fun familyHistoryHeldResponseCannotPublishAfterVisibilityRetirement() {
        heldReaderRetires("family_history", "$base/family-history",
            """{"entries":[{"shared_id":"retired","record_type":"condition","title":"Retired shared condition","degree":1}]}""",
            """{"entries":[]}""", "Retired shared condition",
        ) { repo, session -> FamilyHistoryScreen(repo, session) }
    }
    @Test fun catalogueHeldResponseCannotAdoptAfterAvailabilityRetirement() {
        heldReaderRetires("labs", "$base/condition-catalog",
            """{"concepts":[{"label":"Retired coded suggestion","icd10":"J45","category":"Condition"}]}""",
            """{"concepts":[]}""", "Retired coded suggestion",
            prepare = { compose.mainClock.advanceTimeBy(350); compose.waitForIdle() },
        ) { repo, session ->
            AddRecordDialog("mem-1", repo, FAMILY_ID, {}, {}, session = session,
                defaultTitle = "asthma", defaultOccurredOn = "2026-10-16")
        }
    }
    @Test fun screeningHeldHistoryCannotRestoreAnEarlierRecommendation() {
        heldReaderRetires("family_history", "$base/members/mem-1/hereditary-risk",
            """[{"title":"colorectal cancer","degree":1}]""", "[]", "A first-degree relative has a related condition",
        ) { repo, session -> ScreeningScreen(repo, session, "mem-1") }
        compose.awaitText("Bowel cancer screening")
        compose.onNodeWithText("Bowel cancer screening").performClick()
        compose.onAllNodesWithText("A first-degree relative has a related condition", substring = true).assertCountEquals(0)
    }
    @Test fun treeHeldAnnotationsCannotReturnAfterVisibilityRetirement() {
        val vm = testViewModel(api.repository())
        heldReaderRetires("family_history", "$base/family-history",
            """{"entries":[{"shared_id":"retired","record_type":"condition","title":"Retired inherited condition","source_member_id":"unmatched-person","degree":1}]}""",
            """{"entries":[]}""", "1 hereditary flag without a matched person in this view.",
        ) { _, session -> TreeScreen(vm, session, {}) }
    }
    private fun shellAvailability(resolution: FlagResolution, capture: String) {
        val vm = testViewModel(api.repository())
        current.value = enabled.copy(flagResolution = resolution)
        api.on("$base/inbox", "[]")
        render { MainShell(vm, AuthState.LoggedIn(it), foregroundServices = false, initialDestination = "inbox") }
        compose.onAllNodesWithText("Checking page availability").assertCountEquals(0)
        if (resolution == FlagResolution.ERROR) {
            compose.waitUntilShowing(10_000) { count("$base/inbox") == 1 }
            // The request being seen is not the page being drawn: wait for the answer's empty state (the two
            // cards under it keep their own loaders, so there is no loader to wait out) and settle the frame.
            compose.awaitText("Nothing to file")
            // The Email in card resolves on its own read; the trusted-senders card keeps its loader.
            compose.awaitText("Email-in receiving is unavailable on this deployment")
            compose.waitForIdle()
        } else Assert.assertEquals(0, count("$base/inbox"))
        compose.capture(capture)
        assertNoWrites()
    }
    @Test fun pendingInboxRetainsDestination() = shellAvailability(FlagResolution.PENDING, "actual-shell-flags-pending-inbox")
    @Test fun errorInboxRetainsDestination() = shellAvailability(FlagResolution.ERROR, "actual-shell-flags-error-inbox")
    @Test fun ownedInboxHistoryRemainsReadableWhenReceivingIsOff() {
        val vm = testViewModel(api.repository())
        api.on("$base/inbox", "[]")
        current.value = enabled.copy(featureFlags = enabled.featureFlags + ("email_in" to false))
        render { MainShell(vm, AuthState.LoggedIn(it), foregroundServices = false, initialDestination = "inbox") }
        compose.waitUntilShowing(10_000) { count("$base/inbox") == 1 }
        assertNoWrites()
    }
    @Test fun selfHiddenGeneticsRestoresThroughCanonicalAction() {
        val repo = api.repository()
        val hidden = enabled.copy(me = enabled.me.copy(hidden_features = listOf("genetics")))
        val profile = java.util.concurrent.atomic.AtomicReference(hidden.me)
        val gson = com.google.gson.Gson()
        api.onMethodResponse("me", "GET") {
            okhttp3.mockwebserver.MockResponse().setHeader("Content-Type", "application/json").setBody(gson.toJson(profile.get()))
        }
        api.onMethodResponse("me", "PATCH") {
            profile.set(enabled.me)
            okhttp3.mockwebserver.MockResponse().setHeader("Content-Type", "application/json").setBody(gson.toJson(enabled.me))
        }
        api.onQuery("feature-flags", mapOf("family_id" to FAMILY_ID), gson.toJson(enabled.featureFlags))
        val vm = compose.loggedInTestViewModel(repo, hidden)
        compose.renderScreen(widthDp = 390) {
            val auth = vm.auth
            if (auth is AuthState.LoggedIn) MainShell(vm, auth, foregroundServices = false, initialDestination = "genetics")
        }
        compose.awaitText("Turn Genetics on")
        Assert.assertEquals(0, count("$base/genetic-variants"))
        compose.onNodeWithText("Turn Genetics on").performScrollTo().performClick()
        compose.waitUntilShowing(10_000) { count("$base/genetic-variants") == 1 }
        Assert.assertTrue((vm.auth as AuthState.LoggedIn).session.me.hidden_features.isEmpty())
        Assert.assertEquals(1, api.requests.count { it == "PATCH me" })
        Assert.assertTrue(api.requestUrls.filter { it.substringBefore('?').endsWith("feature-flags") }
            .all { it.contains("family_id=$FAMILY_ID") })
        Assert.assertTrue(api.requests.none { it == "POST $base/measurements" || it == "POST $base/lab-panels" })
    }
    @Test fun missingOfflineFlagSnapshotStaysOnRouteAndActualRetryResolvesIt() {
        val vault = com.dossiermd.data.offline.OfflineVault(tmp.newFolder(), key = {
            javax.crypto.spec.SecretKeySpec(ByteArray(32) { 7 }, "AES")
        })
        val repo = api.repository(vault)
        compose.clearSessionStore(repo.tokens)
        val vm = testViewModel(repo)
        compose.waitUntilShowing(5_000) { vm.auth == AuthState.LoggedOut }
        val gson = com.google.gson.Gson()
        val missing = compose.runSessionIo {
            vault.setActiveScope(enabled.me.id, FAMILY_ID)
            vault.write(enabled.me.id, FAMILY_ID, com.dossiermd.data.offline.VaultDatasets.ME, gson.toJson(enabled.me))
            vault.write(enabled.me.id, FAMILY_ID, com.dossiermd.data.offline.VaultDatasets.MEMBERS, "[$member]")
            vault.write(enabled.me.id, FAMILY_ID, com.dossiermd.data.offline.VaultDatasets.RECORDS, """{"rows":[],"complete":true}""")
            repo.tokens.save(com.dossiermd.data.TokenPair("access", "refresh"))
            requireNotNull(repo.loadSessionOffline())
        }
        Assert.assertEquals(FlagResolution.ERROR, missing.flagResolution)
        Assert.assertFalse(missing.featureFlagsLive)
        Assert.assertTrue(api.requests.isEmpty())
        // Until "Try again" the account cannot be read: the shell's recovery reads fail, explicitly
        // (strict fixtures count every unconfigured request), and the test then replaces this route
        // with the real answer below.
        api.on("me", """{"detail":"down"}""", 503)
        compose.publishTestSession(vm, missing)
        compose.runOnIdle { vm.onAppForegrounded() }
        compose.renderScreen(widthDp = 390) {
            val auth = vm.auth
            if (auth is AuthState.LoggedIn) MainShell(vm, auth, foregroundServices = false, initialDestination = "genetics")
        }
        compose.awaitText("Page availability couldn't be checked.")
        Assert.assertEquals(0, count("$base/genetic-variants"))
        api.on("me", gson.toJson(enabled.me))
            .onQuery("feature-flags", mapOf("family_id" to FAMILY_ID), gson.toJson(enabled.featureFlags))
            .on("$base/supplement-intakes", "[]").on("$base/journal-entries", "[]")
            .on("$base/newborn-logs", "[]").on("$base/daily-checkins", "[]")
            .on("$base/stand-tests", "[]").on("$base/condition-pack-catalog", """{"packs":[]}""")
        compose.onNodeWithText("Try again").performClick()
        compose.waitUntilShowing(10_000) { count("$base/genetic-variants") == 1 }
        val resolved = (vm.auth as AuthState.LoggedIn).session
        Assert.assertEquals(FlagResolution.RESOLVED, resolved.flagResolution)
        Assert.assertEquals(FAMILY_ID, resolved.activeFamilyId)
        Assert.assertTrue(resolved.featureFlagsLive)
        Assert.assertEquals(enabled.me.id to FAMILY_ID, vault.activeScope())
        Assert.assertTrue(api.requestUrls.filter { it.substringBefore('?').endsWith("feature-flags") }
            .all { it.contains("family_id=$FAMILY_ID") })
        Assert.assertTrue(api.requests.none { it.startsWith("POST ") || it.startsWith("PATCH ") || it.startsWith("DELETE ") })
    }
    @Test fun policy404KeepsAcceptedSessionAndCredentialsInRealShell() {
        val repo = api.repository()
        api.on("$base/genetic-variants", """{"detail":"feature_not_available"}""", 404)
        val vm = compose.loggedInTestViewModel(repo, enabled)
        compose.renderScreen(widthDp = 390) {
            val auth = vm.auth
            if (auth is AuthState.LoggedIn) MainShell(vm, auth, foregroundServices = false, initialDestination = "genetics")
        }
        compose.awaitText("Could not load genetic variants")
        Assert.assertEquals(1, count("$base/genetic-variants"))
        Assert.assertEquals(enabled.me.id, (vm.auth as AuthState.LoggedIn).session.me.id)
        Assert.assertEquals(FAMILY_ID, (vm.auth as AuthState.LoggedIn).session.activeFamilyId)
        Assert.assertTrue(compose.runSessionIo { repo.hasSession() })
        assertNoWrites()
    }
    @Test fun ownedInboxDetailAndPartRetryWaitForCoreResolution() {
        val detail = "$base/inbox/mail-1"
        val part = "$detail/parts/1"
        api.on(detail, """{"id":"mail-1","status":"ready","received_at":"2026-10-20T12:00:00Z","expires_at":"2026-11-20T12:00:00Z","subject":"Synthetic email","body_text":"Synthetic body","parts":[{"part_id":"1","filename":"Synthetic attachment.pdf","kind":"attachment","content_type":"application/pdf","size":10}],"proposals":[]}""")
            .on(part, "{}", 503)
        val vm = testViewModel(api.repository())
        render { MainShell(vm, AuthState.LoggedIn(it), foregroundServices = false, initialDestination = "inbox/mail-1") }
        for ((index, supplied) in states("email_in").withIndex()) {
            advance(supplied)
            if (index == 0) {
                Assert.assertEquals(0, count(detail))
                Assert.assertEquals(0, count(part))
                compose.onAllNodesWithText("Synthetic attachment.pdf").assertCountEquals(0)
            } else {
                compose.awaitText("Synthetic attachment.pdf")
                compose.onNodeWithText("Synthetic attachment.pdf").performScrollTo().performClick()
                compose.waitUntilShowing(10_000) { count(part) == index }
                Assert.assertEquals(index, count(detail))
            }
        }
        assertNoWrites()
    }
    private fun geneticsError(largeDark: Boolean) {
        val vm = testViewModel(api.repository())
        api.on("$base/genetic-variants", "{}", 503)
        current.value = enabled
        compose.renderScreen(widthDp = 390, theme = if (largeDark) ThemeMode.DARK else ThemeMode.LIGHT,
            fontScale = if (largeDark) 2f else 1f, highContrast = largeDark) {
            MainShell(vm, AuthState.LoggedIn(current.value), foregroundServices = false, initialDestination = "genetics")
        }
        compose.awaitText("Could not load genetic variants")
        // No golden: the failed-read card prints the attempt's wall-clock time ("HTTP 503 · 2:04 AM", from
        // System.currentTimeMillis, which neither Robolectric nor the screen lets a test pin), so a capture
        // would change on every run. Tracked as an issue: capture once the read card takes an injectable clock.
        assertNoWrites()
    }
    @Test fun actualShellGeneticsError() = geneticsError(false)
    @Test fun actualShellGeneticsErrorLargeDark() = geneticsError(true)
}
