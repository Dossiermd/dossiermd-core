package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.datastore.preferences.core.edit
import com.dossiermd.data.Me
import com.dossiermd.data.ProfileUpdate
import com.dossiermd.data.offline.OfflinePolicy
import com.google.gson.Gson
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.launch
import kotlinx.coroutines.async
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import retrofit2.HttpException
import retrofit2.Response

// Twins: web AuthProvider/SettingsPage tests ↔ iOS AccountFormatPreferencesTests.swift.
@org.junit.runner.RunWith(org.robolectric.RobolectricTestRunner::class)
@org.robolectric.annotation.Config(sdk = [36], application = android.app.Application::class)
class AccountFormatPreferencesTest {
    @get:org.junit.Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:org.junit.Rule val compose = androidx.compose.ui.test.junit4.v2.createComposeRule()
    @get:org.junit.Rule val tmp = org.junit.rules.TemporaryFolder()
    private lateinit var previousZone: java.util.TimeZone
    @org.junit.Before fun resetDevice() {
        previousZone = java.util.TimeZone.getDefault()
        java.util.TimeZone.setDefault(java.util.TimeZone.getTimeZone("UTC"))
        compose.runSessionIo {
            val tokens = com.dossiermd.data.TokenStore(org.robolectric.RuntimeEnvironment.getApplication())
            tokens.clear(); tokens.discardLegacyFormatPreferences()
        }
        OfflineState.nowMs = { java.time.Instant.parse("2026-06-22T12:00:00Z").toEpochMilli() }
        DateFormatPrefs.clear()
    }
    @org.junit.After fun resetFormat() {
        java.util.TimeZone.setDefault(previousZone)
        DateFormatPrefs.clear(); OfflineState.nowMs = System::currentTimeMillis
        compose.runSessionIo {
            val tokens = com.dossiermd.data.TokenStore(org.robolectric.RuntimeEnvironment.getApplication())
            tokens.clear(); tokens.discardLegacyFormatPreferences()
        }
    }

    private val gson = Gson()
    private fun renderAccountFormatControls(vm: MainViewModel) {
        compose.renderScreen {
            // Settings supplies this ColumnScope; Box would overlay the date and time hit targets.
            SectionCard("Date & time") {
                AccountFormatControls(vm, (vm.auth as AuthState.LoggedIn).session.me)
            }
        }
    }

    private fun assertProfilePatches(api: FakeApi, vararg expected: String) {
        val actual = api.requestBodies.filter { it.first == "PATCH" && it.second == "me" }
            .map { gson.fromJson(it.third, com.google.gson.JsonObject::class.java) }
        assertEquals(expected.map { gson.fromJson(it, com.google.gson.JsonObject::class.java) }, actual)
    }

    @Test fun sessionConditionWaitDrainsMainContinuations() {
        var completed = false
        android.os.Handler(android.os.Looper.getMainLooper()).post { completed = true }
        compose.waitForSessionCondition { completed }
        assertTrue(completed)
    }

    @Test fun sessionIoAllowsTheMainPublicationThatOfflineRestoreNeeds() {
        val main = compose.runSessionIo {
            kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.Main.immediate) {
                android.os.Looper.myLooper() == android.os.Looper.getMainLooper()
            }
        }
        assertTrue(main)
    }

    @Test fun stalledSessionIoFailsFastAndCancelsItsWorker() {
        val cancelled = kotlinx.coroutines.CompletableDeferred<Unit>()
        val result = runCatching {
            compose.runSessionIo(timeoutMs = 1_000) {
                try { kotlinx.coroutines.awaitCancellation() } finally { cancelled.complete(Unit) }
            }
        }
        assertTrue(result.exceptionOrNull() is AssertionError)
        compose.waitForSessionCondition { cancelled.isCompleted }
    }

    private val oldMe = """{"id":"00000000-0000-0000-0000-000000000001","email":"format@example.com",
        "email_status":"unchecked","pending_email":null,"display_name":"Format",
        "is_superuser":false,"is_demo":false,"country":"GB","timezone":"Asia/Kathmandu",
        "temperature_unit":null,"unit_system":null,"location_cell":null,
        "hidden_features":["cycle"],"favorite_hubs":[],"onboarding":{"welcome":"done"},
        "disclaimer_acknowledged_at":null,"units":[]}"""

    @Suppress("UNCHECKED_CAST")
    private suspend fun seedLegacyPreferences() {
        // Called only in runSessionIo: an independent IO scope, with Main pumped and a 10 s bound.
        // Seed old keys without reintroducing a production legacy setter.
        val accessor = Class.forName("com.dossiermd.data.TokenStoreKt").declaredMethods.first {
            it.name.endsWith("getDataStore") && it.parameterCount == 1
        }.apply { isAccessible = true }
        val store = accessor.invoke(null, org.robolectric.RuntimeEnvironment.getApplication()) as
            androidx.datastore.core.DataStore<androidx.datastore.preferences.core.Preferences>
        kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.IO) {
            store.edit {
                it[androidx.datastore.preferences.core.stringPreferencesKey("date_style")] = "mdy"
                it[androidx.datastore.preferences.core.stringPreferencesKey("time_style")] = "h12"
                it[androidx.datastore.preferences.core.stringPreferencesKey("account_time_zone")] = "Pacific/Honolulu"
            }
        }
    }

    @Test fun oldOwnedVaultUsesCountryAutomaticAndNotLegacyStyles() = compose.runSessionIo {
        val api = FakeApi()
        try {
            val me = gson.fromJson(oldMe, Me::class.java).copy(units = testSession().me.units)
            val vault = com.dossiermd.data.offline.OfflineVault(tmp.newFolder(), { javax.crypto.spec.SecretKeySpec(ByteArray(32) { 7 }, "AES") })
            val repo = api.repository(vault = vault)
            seedLegacyPreferences()
            assertEquals(LegacyFormatPreferences("mdy", "h12"), repo.tokens.readLegacyFormatPreferences())
            vault.setActiveScope(me.id, FAMILY_ID)
            vault.write(me.id, FAMILY_ID, com.dossiermd.data.offline.VaultDatasets.ME, gson.toJson(me))
            DateFormatPrefs.apply(AccountFormatPreferences(country = "US", date_style = "mdy", time_style = "h12"))
            val session = repo.loadSessionOffline()
            assertEquals(me.id, session?.me?.id)
            assertEquals("auto", DateFormatPrefs.dateStyle)
            assertEquals("auto", DateFormatPrefs.timeStyle)
            assertEquals("22/06/2026", fmtDate("2026-06-22"))
            assertEquals("08:05", fmtTime("08:05"))
        } finally { api.stop() }
    }

    @Test fun headlessCacheRequiresMatchingActiveOwnerAndRejectsRetiredWrites() = compose.runSessionIo {
        val api = FakeApi()
        try {
            val me = gson.fromJson(oldMe, Me::class.java).copy(units = testSession().me.units)
            var keyAvailable = true
            val vault = com.dossiermd.data.offline.OfflineVault(tmp.newFolder(), {
                check(keyAvailable); javax.crypto.spec.SecretKeySpec(ByteArray(32) { 7 }, "AES")
            })
            val repo = api.repository(vault = vault)
            repo.tokens.save(com.dossiermd.data.TokenPair("A", "A"))
            vault.setActiveScope(me.id, FAMILY_ID)
            val generation = repo.tokens.displayGeneration()
            repo.persistDisplayPrefs(me, generation)
            seedLegacyPreferences()
            vault.forgetOpened(); keyAvailable = false
            DateFormatPrefs.clear()
            // A locked vault has an owner marker but no decryptable ME. The owned cache retains its zone.
            val context = repo.applyStoredDisplayPrefs()
            assertEquals("Asia/Kathmandu", context.timezone)
            assertNull(DateFormatPrefs.timeZone) // Headless display never mutates the visible UI.
            vault.setActiveScope("B", FAMILY_ID)
            repo.tokens.save(com.dossiermd.data.TokenPair("B", "B"))
            seedLegacyPreferences() // B must ignore A's unowned scalar even if it survives an old client.
            repo.persistDisplayPrefs(me, generation)
            val next = repo.applyStoredDisplayPrefs()
            assertNull(next.country)
            assertEquals("UTC", next.timezone)
            assertNull(DateFormatPrefs.timeZone)
            assertNull(repo.tokens.accountDisplaySnapshot("B"))
        } finally { api.stop() }
    }

    @Test fun liveLoadWithoutPreferenceApplicationLeavesVisibleContextUntouched() = compose.runSessionIo {
        val api = FakeApi()
        try {
            val me = testSession().me.copy(country = "GB", timezone = "UTC")
            api.on("me", gson.toJson(me)).on("families/$FAMILY_ID/members", "[]").on("feature-flags", "{}")
            val repo = api.repository()
            DateFormatPrefs.apply(AccountFormatPreferences(country = "US", timezone = "Asia/Tokyo"))
            val before = DateFormatPrefs.context
            repo.loadSession(refreshVault = false, applyPreferences = false)
            assertEquals(before, DateFormatPrefs.context)
        } finally { api.stop() }
    }

    @Test fun settingsOfferSendsAnExplicitPatchAndShowsFailureWithoutChangingConfirmedFormat() {
        val api = FakeApi().onMethod("me", "PATCH", """{"detail":"invalid"}""", statusCode = 422)
        try {
            val repo = api.repository()
            compose.runSessionIo { seedLegacyPreferences() }
            val me = testSession().me.copy(country = "GB", timezone = "UTC")
            val vm = compose.loggedInTestViewModel(repo, testSession().copy(me = me))
            compose.runOnIdle {
                repo.applySessionPrefs(me)
            }
            renderAccountFormatControls(vm)
            compose.waitForSessionCondition { vm.legacyFormatPreferences != null }
            compose.onNodeWithText("Use this device's saved date and time format for your account?").assertExists()
            assertFalse(api.requests.any { it == "PATCH me" })
            compose.onNodeWithText("Use Automatic").performClick()
            compose.waitForSessionCondition { vm.formatSaveReceipt == "Couldn't save. Try again." }
            compose.onNodeWithText("Couldn't save. Try again.").assertExists()
            assertEquals("auto", DateFormatPrefs.dateStyle)
            assertProfilePatches(api, """{"date_style":"auto","time_style":"auto"}""")
            assertEquals(LegacyFormatPreferences("mdy", "h12"), vm.legacyFormatPreferences)
        } finally { api.stop() }
    }

    @Test fun lateLiveResponseCannotPublishOrWriteAfterAccountReplacement() = compose.runSessionIo {
        val api = FakeApi()
        try {
            val vault = com.dossiermd.data.offline.OfflineVault(tmp.newFolder()) { javax.crypto.spec.SecretKeySpec(ByteArray(32) { 7 }, "AES") }
            val repo = api.repository(vault = vault)
            repo.tokens.save(com.dossiermd.data.TokenPair("A", "A"))
            val me = testSession().me.copy(country = "GB", timezone = "UTC")
            api.on("me", gson.toJson(me), bodyDelayMs = 300)
            val pending = async(kotlinx.coroutines.Dispatchers.IO) {
                runCatching { repo.loadSession(refreshVault = false) }
            }
            while (!api.requests.contains("GET me")) kotlinx.coroutines.delay(5)
            repo.tokens.clear(); repo.tokens.save(com.dossiermd.data.TokenPair("B", "B"))
            vault.setActiveScope("B", FAMILY_ID)
            DateFormatPrefs.apply(AccountFormatPreferences(country = "US", timezone = "UTC"))
            assertTrue(pending.await().exceptionOrNull() is kotlinx.coroutines.CancellationException)
            assertEquals("US", DateFormatPrefs.context.country)
            assertEquals("B", vault.activeScope()?.first)
            assertNull(repo.tokens.accountDisplaySnapshot("B"))
        } finally { api.stop() }
    }

    @Test fun successfulSettingsPickSendsOnlyOneFieldAndUpdatesTheSelectedControl() {
        val initial = testSession().me.copy(country = "GB", timezone = "UTC")
        val api = FakeApi().onMethod("me", "PATCH", gson.toJson(initial.copy(date_style = "mdy")))
        try {
            val repo = api.repository()
            val vm = compose.loggedInTestViewModel(repo, testSession().copy(me = initial))
            renderAccountFormatControls(vm)
            compose.onNodeWithText("MM/DD/YYYY").performClick()
            compose.waitForSessionCondition { api.requestBodies.any { it.first == "PATCH" && it.second == "me" } }
            assertProfilePatches(api, """{"date_style":"mdy"}""")
            compose.waitForSessionCondition { vm.formatSaveReceipt == "Saved" }
            compose.onNodeWithText("MM/DD/YYYY").assertIsSelected()
            assertEquals("06/22/2026", fmtDate("2026-06-22"))
            assertEquals("auto", vm.timeStyle)
            compose.runSessionIo { repo.tokens.clear() }
            assertEquals("auto", DateFormatPrefs.dateStyle)
            assertNull(DateFormatPrefs.context.country)
            assertProfilePatches(api, """{"date_style":"mdy"}""")
        } finally { api.stop() }
    }

    // Twins: SettingsPage.test.tsx legacy import ordering ↔ AccountFormatPreferencesTests.swift.
    @Test fun importCannotOverwriteNewerDateAndTimePicks() = formatImportOrdering(importFirst = true)
    @Test fun queuedImportRetainsItsCandidateAfterEarlierPickerSaves() = formatImportOrdering(importFirst = false)
    @Test fun failedQueuedImportRetainsItsCandidateForRetry() = formatImportOrdering(importFirst = false, retryImport = true)
    private fun formatImportOrdering(importFirst: Boolean, retryImport: Boolean = false) {
        val initial = testSession().me.copy(country = "GB", timezone = "UTC", date_style = null, time_style = null)
        var server = initial
        var calls = 0
        var refused = false
        val gate = ControlledResponse()
        val api = FakeApi().onMethodResponse("me", "PATCH") { request ->
            val patch = gson.fromJson(request.body.clone().readUtf8(), ProfileUpdate::class.java)
            if (retryImport && !refused && patch.date_style != null && patch.time_style != null) {
                refused = true
                return@onMethodResponse okhttp3.mockwebserver.MockResponse().setResponseCode(503)
                    .setHeader("Content-Type", "application/json").setBody("""{"detail":"unavailable"}""")
            }
            server = server.copy(date_style = patch.date_style ?: server.date_style, time_style = patch.time_style ?: server.time_style)
            if (++calls == 1) gate.respond(gson.toJson(server))
            else okhttp3.mockwebserver.MockResponse().setHeader("Content-Type", "application/json").setBody(gson.toJson(server))
        }
        try {
            val vm = compose.loggedInTestViewModel(api.repository(), testSession().copy(me = initial))
            compose.runOnIdle {
                vm.legacyFormatPreferences = LegacyFormatPreferences("mdy", "h12")
                if (importFirst) vm.importFormatStyles(false) else vm.updateDateStyle("dmy")
            }
            compose.waitForSessionCondition { gate.isPending }
            compose.runOnIdle {
                vm.updateDateStyle("ymd")
                if (!importFirst) vm.importFormatStyles(false)
                vm.updateTimeStyle("h24")
            }
            assertEquals(1, api.requests.count { it == "PATCH me" })
            assertEquals("Saving…", vm.formatSaveReceipt)
            gate.release()
            compose.waitForSessionCondition { vm.formatControl("time_style").phase == SavePhase.saved }
            if (retryImport) {
                assertNull(vm.legacyFormatPreferences)
                assertEquals(SavePhase.failed, vm.formatControl("import").phase)
                compose.runOnIdle { vm.formatControl("import").retry() }
                compose.waitForSessionCondition { vm.formatControl("import").phase == SavePhase.saved }
            }
            val expected = if (importFirst) arrayOf(
                """{"date_style":"mdy","time_style":"h12"}""", """{"date_style":"ymd"}""", """{"time_style":"h24"}"""
            ) else arrayOf(
                """{"date_style":"dmy"}""", """{"date_style":"ymd"}""", """{"date_style":"mdy","time_style":"h12"}""", """{"time_style":"h24"}"""
            )
            val allExpected = if (retryImport) expected + """{"date_style":"mdy","time_style":"h12"}""" else expected
            assertProfilePatches(api, *allExpected)
            assertEquals(if (importFirst) "ymd" else "mdy", vm.selectedDateStyle)
            assertEquals(if (retryImport) "h12" else "h24", vm.selectedTimeStyle)
            assertEquals(vm.selectedDateStyle, DateFormatPrefs.dateStyle)
            assertEquals(vm.selectedTimeStyle, DateFormatPrefs.timeStyle)
            assertNull(vm.legacyFormatPreferences)
            assertEquals(SavePhase.saved, vm.formatControl("import").phase)
        } finally { gate.release(); api.stop() }
    }

    @Test fun aNewerCountryProfileIsNotRevertedByAnOlderStyleReceipt() {
        val initial = testSession().me.copy(country = "GB", timezone = "UTC")
        val latest = initial.copy(country = "US", date_style = "auto")
        val api = FakeApi().onMethod("me", "PATCH", gson.toJson(initial.copy(date_style = "mdy")), bodyDelayMs = 300)
            .on("me", gson.toJson(latest))
        try {
            val repo = api.repository()
            val vm = compose.loggedInTestViewModel(repo, testSession().copy(me = initial))
            renderAccountFormatControls(vm)
            compose.onNodeWithText("MM/DD/YYYY").performClick()
            compose.waitForSessionCondition { api.requests.contains("PATCH me") }
            compose.runOnIdle { vm.viewModelScope.launch { vm.refreshProfile() } }
            compose.waitForSessionCondition { vm.formatSaveReceipt == "Couldn't save. Try again." }
            assertProfilePatches(api, """{"date_style":"mdy"}""")
            assertEquals("US", DateFormatPrefs.context.country)
            assertEquals("auto", DateFormatPrefs.dateStyle)
            compose.onNodeWithText("MM/DD/YYYY").assertIsNotSelected()
            compose.onNodeWithText("Retry: MM/DD/YYYY").assertExists()
            assertEquals("8:05 AM", fmtTime("08:05"))
            assertTrue(api.requests.contains("GET me"))
        } finally { api.stop() }
    }

    @Test fun absentRuntimeLocaleUsesBritishPolicyAndUtcWithoutDevicePreferences() {
        val context = resolveFormatContext(AccountFormatPreferences(), DisplayRuntime("", "invalid"))
        assertEquals("dmy", context.dateOrder); assertEquals("h24", context.hourCycle); assertEquals("UTC", context.timezone)
    }

    @Test
    fun oldPayloadDecodesWithNullStyles() {
        val me = gson.fromJson(oldMe, Me::class.java)
        assertNull(me.date_style)
        assertNull(me.time_style)
        assertEquals("Asia/Kathmandu", me.timezone)
        assertEquals(listOf("cycle"), me.hidden_features)
        assertEquals(mapOf("welcome" to "done"), me.onboarding)
    }

    @Test
    fun explicitNullStylesDecode() {
        val body = oldMe.dropLast(1) + """, "date_style":null,"time_style":null}"""
        val me = gson.fromJson(body, Me::class.java)
        assertNull(me.date_style)
        assertNull(me.time_style)
    }

    @Test
    fun missingStylesDecodeIndependently() {
        val dateOnly = gson.fromJson(oldMe.dropLast(1) + """, "date_style":"long"}""", Me::class.java)
        assertEquals("long", dateOnly.date_style)
        assertNull(dateOnly.time_style)
        val timeOnly = gson.fromJson(oldMe.dropLast(1) + """, "time_style":"h12"}""", Me::class.java)
        assertNull(timeOnly.date_style)
        assertEquals("h12", timeOnly.time_style)
    }

    @Test
    fun explicitStylesRoundTrip() {
        for (date in listOf("auto", "dmy", "mdy", "ymd", "long")) {
            for (time in listOf("auto", "h12", "h24")) {
                val body = oldMe.dropLast(1) + """, "date_style":"$date","time_style":"$time"}"""
                val me = gson.fromJson(body, Me::class.java)
                val restored = gson.fromJson(gson.toJson(me), Me::class.java)
                assertEquals(date, restored.date_style)
                assertEquals(time, restored.time_style)
                val patch = ProfileUpdate(date_style = date, time_style = time)
                val json = gson.toJsonTree(patch).asJsonObject
                assertEquals(date, json["date_style"].asString)
                assertEquals(time, json["time_style"].asString)
            }
        }
    }

    @Test
    fun oldProfilePatchOmitsStyles() {
        val patch = gson.fromJson("""{"unit_system":"imperial"}""", ProfileUpdate::class.java)
        assertNull(patch.date_style)
        assertNull(patch.time_style)
        assertEquals("""{"unit_system":"imperial"}""", gson.toJson(patch))
    }

    @Test
    fun styleValidationRefusalDoesNotEndSession() {
        fun failure(status: Int, media: String, body: String): HttpException = HttpException(
            Response.error<Any>(status, body.toResponseBody(media.toMediaType()))
        )
        val invalid = failure(422, "application/json", """{"detail":[{"type":"literal_error",
            "loc":["body","time_style"],"msg":"Input should be 'auto', 'h12' or 'h24'"}]}""")
        assertFalse(OfflinePolicy.isApiRejection(invalid))
        for (status in listOf(401, 403)) {
            assertTrue(OfflinePolicy.isApiRejection(failure(status, "application/json", """{"detail":"refused"}""")))
            assertFalse(OfflinePolicy.isApiRejection(failure(status, "text/html", "<html>Sign in</html>")))
        }
    }
    // TWIN: iOS testSupersededReconciliationRetainsAttemptAndFinishesSaving.
    @Test fun supersededReconciliationRetainsAttemptAndFinishesSaving() {
        val initial = testSession().me.copy(country = "GB", timezone = "UTC")
        val style = ControlledResponse(); val reconciliation = ControlledResponse()
        val api = FakeApi().onMethodResponse("me", "PATCH") { style.respond(gson.toJson(initial.copy(date_style = "mdy"))) }
            .onMethodResponse("me", "GET") { reconciliation.respond(gson.toJson(initial.copy(timezone = "Asia/Tokyo"))) }
        try {
            val repo = api.repository()
            val vm = compose.loggedInTestViewModel(repo, testSession().copy(me = initial))
            renderAccountFormatControls(vm)
            compose.onNodeWithText("MM/DD/YYYY").performClick()
            compose.waitForSessionCondition { style.isPending }
            assertProfilePatches(api, """{"date_style":"mdy"}""")
            api.onMethodResponse("me", "PATCH") { okhttp3.mockwebserver.MockResponse().setHeader("Content-Type", "application/json").setBody(gson.toJson(initial.copy(timezone = "Asia/Tokyo"))) }
            var timezoneDone = false
            compose.runOnIdle { vm.viewModelScope.launch { vm.saveProfile(ProfileUpdate(timezone = "Asia/Tokyo")); timezoneDone = true } }
            compose.waitForSessionCondition { timezoneDone }
            assertTrue(style.isPending)
            style.release()
            compose.waitForSessionCondition { reconciliation.isPending }
            api.onMethodResponse("me", "PATCH") { okhttp3.mockwebserver.MockResponse().setHeader("Content-Type", "application/json").setBody(gson.toJson(initial)) }
            var newerDone = false
            compose.runOnIdle { vm.viewModelScope.launch { vm.saveProfile(ProfileUpdate(timezone = "UTC")); newerDone = true } }
            compose.waitForSessionCondition { newerDone }
            assertTrue(reconciliation.isPending)
            assertEquals("Saving…", vm.formatSaveReceipt)
            reconciliation.release()
            compose.waitForSessionCondition { vm.formatSaveReceipt == "Couldn't save. Try again." }
            compose.onNodeWithText("MM/DD/YYYY").assertIsNotSelected()
            compose.onNodeWithText("Retry: MM/DD/YYYY").assertExists()
            assertEquals("auto", DateFormatPrefs.dateStyle)
        } finally { style.release(); reconciliation.release(); api.stop() }
    }

    @Test fun malformedOfflineCountriesUseSafeBritishFallback() {
        for (country in listOf("constructor", "__proto__", "us", "")) {
            val context = resolveFormatContext(AccountFormatPreferences(country = country), DisplayRuntime("en-GB", "UTC"))
            assertEquals("dmy", context.dateOrder); assertEquals("h24", context.hourCycle)
            assertEquals("22/06/2026", fmtDate("2026-06-22", context))
            assertEquals("08:05", fmtTime("08:05", context))
        }
    }

    @Test fun failedChoiceRollsBackAndKeepsNamedRetryUntilConfirmed() {
        val initial = testSession().me.copy(country = "GB", timezone = "UTC")
        val api = FakeApi().onMethod("me", "PATCH", """{"detail":"invalid"}""", statusCode = 422)
        try {
            val repo = api.repository()
            val vm = compose.loggedInTestViewModel(repo, testSession().copy(me = initial))
            renderAccountFormatControls(vm)
            compose.onNodeWithText("MM/DD/YYYY").performClick()
            compose.waitForSessionCondition { vm.formatSaveReceipt == "Couldn't save. Try again." }
            assertProfilePatches(api, """{"date_style":"mdy"}""")
            compose.onNodeWithText("MM/DD/YYYY").assertIsNotSelected()
            compose.onNodeWithText("Retry: MM/DD/YYYY").assertExists()
            compose.onNodeWithText("Couldn't save. Try again.").assert(
                SemanticsMatcher.expectValue(androidx.compose.ui.semantics.SemanticsProperties.LiveRegion, androidx.compose.ui.semantics.LiveRegionMode.Polite))
            assertEquals("auto", DateFormatPrefs.dateStyle)
            assertEquals("22/06/2026", fmtDate("2026-06-22"))
            api.onMethod("me", "PATCH", gson.toJson(initial.copy(date_style = "mdy")), statusCode = 200)
            compose.onNodeWithText("Try again").performClick()
            compose.waitForSessionCondition { vm.formatSaveReceipt == "Saved" }
            assertProfilePatches(api, """{"date_style":"mdy"}""", """{"date_style":"mdy"}""")
            compose.onNodeWithText("MM/DD/YYYY").assertIsSelected()
            compose.onNodeWithText("Couldn't save. Try again.").assertDoesNotExist()
            assertEquals("mdy", DateFormatPrefs.dateStyle)
            api.onMethod("me", "PATCH", """{"detail":"invalid"}""", statusCode = 422)
            compose.onNodeWithText("D Mon YYYY").performClick()
            compose.waitForSessionCondition { vm.formatSaveReceipt == "Couldn't save. Try again." }
            api.onMethod("me", "PATCH", gson.toJson(initial.copy(date_style = "ymd")), statusCode = 200, bodyDelayMs = 200)
            compose.onNodeWithText("YYYY-MM-DD").performClick()
            compose.onNodeWithText("Couldn't save. Try again.").assertDoesNotExist()
            compose.onNodeWithText("YYYY-MM-DD").assertIsSelected()
            assertEquals("mdy", DateFormatPrefs.dateStyle)
            compose.waitForSessionCondition { vm.formatSaveReceipt == "Saved" }
            assertEquals("ymd", DateFormatPrefs.dateStyle)
        } finally { api.stop() }
    }

    // Twins: web AuthProvider issued-save tests ↔ iOS AccountFormatPreferencesTests.
    @Test fun delayedTimezoneReceiptCannotReplaceNewerStyleInSessionOrVault() = profileCompletionOrder(styleFirst = true)
    @Test fun timezoneCompletingFirstDoesNotRetireLaterStyleWhenReconciliationIsOffline() = profileCompletionOrder(styleFirst = false)
    private fun profileCompletionOrder(styleFirst: Boolean) {
        val initial = testSession().me.copy(country = "GB", timezone = "UTC")
        val timezone = ControlledResponse(); val style = ControlledResponse()
        val api = FakeApi().on("me", "{}", statusCode = 503)
        api.onMethodResponse("me", "PATCH") { request ->
            if (request.body.clone().readUtf8().contains("date_style"))
                style.respond(gson.toJson(initial.copy(timezone = "Asia/Tokyo", date_style = "mdy")))
            else timezone.respond(gson.toJson(initial.copy(timezone = "Asia/Tokyo")))
        }
        try {
            val vault = com.dossiermd.data.offline.OfflineVault(tmp.newFolder()) { javax.crypto.spec.SecretKeySpec(ByteArray(32) { 7 }, "AES") }
            val repo = api.repository(vault = vault)
            val vm = compose.loggedInTestViewModel(repo, testSession().copy(me = initial))
            vault.setActiveScope(initial.id, FAMILY_ID)
            var timezoneDone = false
            var timezoneAccepted: Boolean? = null
            compose.runOnIdle { vm.viewModelScope.launch {
                timezoneAccepted = vm.saveProfile(ProfileUpdate(timezone = "Asia/Tokyo")); timezoneDone = true
            } }
            compose.waitForSessionCondition { timezone.isPending }
            compose.runOnIdle { vm.updateDateStyle("mdy") }
            compose.waitForSessionCondition { style.isPending }
            if (styleFirst) {
                style.release()
                compose.waitForSessionCondition { vm.formatSaveReceipt == "Saved" }
                compose.runOnIdle { assertTrue(timezone.isPending); assertFalse(timezoneDone) }
                timezone.release()
                compose.waitForSessionCondition { timezoneDone }
                assertEquals(false, timezoneAccepted)
            } else {
                timezone.release()
                compose.waitForSessionCondition { timezoneDone }
                // Native latest-issued fencing was already stamped at issue.
                compose.runOnIdle { assertTrue(style.isPending); assertEquals(false, timezoneAccepted) }
                style.release()
                compose.waitForSessionCondition { vm.formatSaveReceipt == "Saved" }
            }
            assertEquals("mdy", (vm.auth as AuthState.LoggedIn).session.me.date_style)
            assertEquals("mdy", DateFormatPrefs.dateStyle)
            compose.waitForSessionCondition { vault.read(initial.id, FAMILY_ID, com.dossiermd.data.offline.VaultDatasets.ME)?.first?.contains("mdy") == true }
            assertEquals("mdy", gson.fromJson(vault.read(initial.id, FAMILY_ID, com.dossiermd.data.offline.VaultDatasets.ME)!!.first, Me::class.java).date_style)
        } finally { timezone.release(); style.release(); api.stop() }
    }

    @Test fun pendingProfileReceiptPublishesNothingDuringDelayedLogout() {
        val initial = testSession().me.copy(country = "GB", timezone = "UTC")
        val save = ControlledResponse(); val logout = ControlledResponse()
        val api = FakeApi().onMethodResponse("me", "PATCH") { save.respond(gson.toJson(initial.copy(date_style = "mdy"))) }
            .onMethodResponse("auth/logout", "POST") { logout.respond("{}") }
        try {
            val vault = com.dossiermd.data.offline.OfflineVault(tmp.newFolder()) { javax.crypto.spec.SecretKeySpec(ByteArray(32) { 7 }, "AES") }
            val repo = api.repository(vault = vault)
            val vm = compose.loggedInTestViewModel(repo, testSession().copy(me = initial))
            compose.runSessionIo { repo.tokens.save(com.dossiermd.data.TokenPair("A", "A")) }
            vault.setActiveScope(initial.id, FAMILY_ID)
            vault.write(initial.id, FAMILY_ID, com.dossiermd.data.offline.VaultDatasets.ME, gson.toJson(initial))
            val stored = vault.read(initial.id, FAMILY_ID, com.dossiermd.data.offline.VaultDatasets.ME)
            val cached = compose.runSessionIo { repo.tokens.accountDisplaySnapshot(initial.id) }
            var saveDone = false
            var accepted: Boolean? = null
            compose.runOnIdle { vm.viewModelScope.launch { accepted = vm.saveProfile(ProfileUpdate(date_style = "mdy")); saveDone = true } }
            compose.waitForSessionCondition { save.isPending }
            val generation = repo.tokens.displayGeneration()
            compose.runOnIdle { vm.logout() }
            compose.waitForSessionCondition { logout.isPending }
            val afterEnding = DateFormatPrefs.context
            assertEquals(generation, repo.tokens.displayGeneration()) // still inside the server wait
            assertFalse(saveDone)
            save.release()
            compose.waitForSessionCondition { saveDone }
            compose.runOnIdle {
                assertTrue(logout.isPending); assertEquals(false, accepted)
                assertEquals(initial, (vm.auth as AuthState.LoggedIn).session.me)
                assertEquals(afterEnding, DateFormatPrefs.context)
            }
            assertEquals(stored, vault.read(initial.id, FAMILY_ID, com.dossiermd.data.offline.VaultDatasets.ME))
            assertEquals(cached, compose.runSessionIo { repo.tokens.accountDisplaySnapshot(initial.id) })
            logout.release()
            compose.waitForSessionCondition { vm.auth is AuthState.LoggedOut }
            assertNull(vault.read(initial.id, FAMILY_ID, com.dossiermd.data.offline.VaultDatasets.ME))
        } finally { save.release(); logout.release(); api.stop() }
    }

    @Test fun twoFeatureIntentsUseFreshConfirmedListsAndKeepUnknownKeys() {
        var me = testSession().me.copy(hidden_features = listOf("cycle", "journal", "future_key"))
        val api = FakeApi().onQuery("feature-flags", mapOf("family_id" to FAMILY_ID), """{"cycle":true,"journal":true}""")
            .onMethodResponse("me", "GET") {
            okhttp3.mockwebserver.MockResponse().setHeader("Content-Type", "application/json").setBody(gson.toJson(me))
        }.onMethodResponse("me", "PATCH") { request ->
            val patch = gson.fromJson(request.body.readUtf8(), ProfileUpdate::class.java)
            me = me.copy(hidden_features = patch.hidden_features!!)
            okhttp3.mockwebserver.MockResponse().setHeader("Content-Type", "application/json").setBody(gson.toJson(me))
        }
        try {
            val vm = compose.loggedInTestViewModel(api.repository(), testSession().copy(me = me))
            var complete = false
            compose.runOnIdle { vm.viewModelScope.launch {
                val a = async { vm.setFeatureVisibility("cycle", true) }
                val b = async { vm.setFeatureVisibility("journal", true) }
                assertTrue(a.await()); assertTrue(b.await()); complete = true
            } }
            compose.waitForSessionCondition { complete }
            val current = (vm.auth as AuthState.LoggedIn).session
            assertEquals(listOf("future_key"), current.me.hidden_features)
            assertTrue(current.featureFlagsLive)
            assertTrue(current.flag("cycle")); assertTrue(current.flag("journal"))
            assertEquals(4, api.requests.count { it == "GET feature-flags" })
            assertTrue(api.requestUrls.filter { it.contains("feature-flags") }.all { it.endsWith("family_id=$FAMILY_ID") })
            assertProfilePatches(api, """{"hidden_features":["journal","future_key"]}""", """{"hidden_features":["future_key"]}""")
        } finally { api.stop() }
    }

    @Test fun featureIntentRequiresFreshTargetFamilyPolicyBeforePatch() {
        val session = testSession().let { it.copy(me = it.me.copy(hidden_features = listOf("journal"))) }
        val api = FakeApi().on("me", gson.toJson(session.me))
            .onQuery("feature-flags", mapOf("family_id" to FAMILY_ID), """{"journal":false}""")
        try {
            val vm = compose.loggedInTestViewModel(api.repository(), session)
            var finished = false
            var failed = false
            compose.runOnIdle { vm.viewModelScope.launch {
                failed = runCatching { vm.setFeatureVisibility("journal", true) }.isFailure
                finished = true
            } }
            compose.waitForSessionCondition { finished }
            assertTrue(failed)
            assertFalse((vm.auth as AuthState.LoggedIn).session.flag("journal"))
            assertTrue(api.requests.contains("GET feature-flags"))
            assertFalse(api.requests.contains("PATCH me"))
        } finally { api.stop() }
    }

    @Test fun failedFeaturePolicyReadKeepsDisplayButBlocksNewWrites() {
        val session = testSession()
        val api = FakeApi().on("me", gson.toJson(session.me)).on("feature-flags", "{}", 503)
        try {
            val vm = compose.loggedInTestViewModel(api.repository(), session)
            var finished = false
            var failed = false
            compose.runOnIdle { vm.viewModelScope.launch {
                failed = runCatching { vm.setFeatureVisibility("journal", false) }.isFailure
                finished = true
            } }
            compose.waitForSessionCondition { finished }
            assertTrue(failed)
            assertTrue((vm.auth as AuthState.LoggedIn).session.featureFlagsError)
            assertEquals(session.featureFlags, (vm.auth as AuthState.LoggedIn).session.featureFlags)
            assertFalse(api.requests.contains("PATCH me"))
        } finally { api.stop() }
    }

    @Test fun failedRevalidationCannotDispatchANewFeatureIntent() {
        val api = FakeApi()
        try {
            val vm = compose.loggedInTestViewModel(api.repository(), testSession().copy(featureFlagsError = true))
            var failed = false
            compose.runOnIdle { vm.viewModelScope.launch {
                failed = runCatching { vm.setFeatureVisibility("journal", false) }.isFailure
            } }
            compose.waitForSessionCondition { failed }
            assertTrue(api.requests.isEmpty())
        } finally { api.stop() }
    }

    @Test fun savedDisplayOnlyFlagsCannotDispatchAFeatureIntent() {
        val api = FakeApi()
        try {
            val vm = compose.loggedInTestViewModel(api.repository(), testSession().copy(featureFlagsLive = false))
            var failed = false
            compose.runOnIdle { vm.viewModelScope.launch {
                failed = runCatching { vm.setFeatureVisibility("journal", false) }.isFailure
            } }
            compose.waitForSessionCondition { failed }
            assertTrue(api.requests.isEmpty())
        } finally { api.stop() }
    }

    @Test fun queuedFeatureIntentsRetireAcrossFamilySwitchAndReturn() {
        val session = testSession()
        val other = session.me.units.first().copy(id = "family-b", is_personal = false)
        val me = session.me.copy(units = session.me.units + other)
        val held = ControlledResponse()
        val api = FakeApi().on("me", gson.toJson(me))
            .onMethodResponse("feature-flags", "GET") { held.respond("""{"journal":true,"cycle":true}""") }
        try {
            val vm = compose.loggedInTestViewModel(api.repository(), session.copy(me = me))
            var finished = false
            var failures = emptyList<Boolean>()
            compose.runOnIdle { vm.viewModelScope.launch {
                val first = async { runCatching { vm.setFeatureVisibility("journal", false) }.isFailure }
                val second = async { runCatching { vm.setFeatureVisibility("cycle", false) }.isFailure }
                failures = listOf(first.await(), second.await())
                finished = true
            } }
            compose.waitForSessionCondition { held.isPending }
            compose.publishTestSession(vm, session.copy(me = me, activeFamilyId = "family-b"))
            compose.publishTestSession(vm, session.copy(me = me))
            held.release()
            compose.waitForSessionCondition { finished }
            assertEquals(listOf(true, true), failures)
            assertEquals(me, (vm.auth as AuthState.LoggedIn).session.me)
            assertEquals(session.featureFlags, (vm.auth as AuthState.LoggedIn).session.featureFlags)
            assertFalse(api.requests.contains("PATCH me"))
            assertEquals(1, api.requests.count { it == "GET me" })
            assertEquals(1, api.requests.count { it == "GET feature-flags" })
        } finally { held.release(); api.stop() }
    }

    @Test fun newFamilyIntentWaitsForDispatchedAccountWideFeatureWrite() = dispatchedFeatureWrite(cancelCaller = false)
    @Test fun disposingFeatureCallerDoesNotReleaseDispatchedAccountWideWrite() = dispatchedFeatureWrite(cancelCaller = true)
    private fun dispatchedFeatureWrite(cancelCaller: Boolean) {
        val initial = testSession()
        val other = initial.me.units.first().copy(id = "family-b", is_personal = false)
        var me = initial.me.copy(units = initial.me.units + other)
        val held = ControlledResponse()
        val patches = java.util.concurrent.atomic.AtomicInteger()
        val api = FakeApi().on("feature-flags", """{"journal":true,"cycle":true}""")
            .onMethodResponse("me", "GET") {
                okhttp3.mockwebserver.MockResponse().setHeader("Content-Type", "application/json").setBody(gson.toJson(me))
            }.onMethodResponse("me", "PATCH") { request ->
                val next = me.copy(hidden_features = gson.fromJson(request.body.readUtf8(), ProfileUpdate::class.java).hidden_features!!)
                val response = if (patches.incrementAndGet() == 1) held.respond(gson.toJson(next))
                else okhttp3.mockwebserver.MockResponse().setHeader("Content-Type", "application/json").setBody(gson.toJson(next))
                me = next
                response
            }
        try {
            val vm = compose.loggedInTestViewModel(api.repository(), initial.copy(me = me))
            var oldFinished = false
            var newFinished = false
            val caller = compose.runOnIdle { vm.viewModelScope.launch {
                runCatching { vm.setFeatureVisibility("journal", false) }
                oldFinished = true
            } }
            compose.waitForSessionCondition { held.isPending }
            if (cancelCaller) compose.runOnIdle { caller.cancel() }
            compose.publishTestSession(vm, initial.copy(me = me, activeFamilyId = "family-b"))
            compose.runOnIdle { vm.viewModelScope.launch {
                assertFalse(vm.setFeatureVisibility("cycle", false))
                newFinished = true
            } }
            compose.waitForIdle()
            assertFalse(newFinished)
            assertEquals(1, api.requests.count { it == "GET me" })
            assertEquals(1, api.requests.count { it == "PATCH me" })
            held.release()
            compose.waitForSessionCondition { oldFinished && newFinished }
            val current = (vm.auth as AuthState.LoggedIn).session
            assertEquals("family-b", current.activeFamilyId)
            assertEquals(listOf("journal", "cycle"), current.me.hidden_features)
            assertEquals(listOf("journal", "cycle"), me.hidden_features)
            assertProfilePatches(api, """{"hidden_features":["journal"]}""", """{"hidden_features":["journal","cycle"]}""")
            assertEquals(listOf("GET me", "PATCH me", "GET me", "PATCH me"), api.requests.filter { it.endsWith(" me") })
        } finally { held.release(); api.stop() }
    }

    @Test fun disposingFeatureCallerDuringFreshReadCannotDispatchItsPatch() {
        val session = testSession()
        val held = ControlledResponse()
        val api = FakeApi().on("me", gson.toJson(session.me))
            .onMethodResponse("feature-flags", "GET") { held.respond("""{"journal":true,"cycle":true}""") }
        try {
            val vm = compose.loggedInTestViewModel(api.repository(), session)
            val caller = compose.runOnIdle { vm.viewModelScope.launch {
                runCatching { vm.setFeatureVisibility("journal", false) }
            } }
            compose.waitForSessionCondition { held.isPending }
            compose.runOnIdle { caller.cancel() }
            held.release()
            // A following intent drains the same transport FIFO before asserting the first never sent.
            var finished = false
            compose.runOnIdle { vm.viewModelScope.launch {
                assertTrue(vm.setFeatureVisibility("cycle", true))
                finished = true
            } }
            compose.waitForSessionCondition { finished }
            assertFalse(api.requests.contains("PATCH me"))
            assertEquals(session.me.hidden_features, (vm.auth as AuthState.LoggedIn).session.me.hidden_features)
        } finally { held.release(); api.stop() }
    }

    @Test fun unitPatchRequiresConfirmedUsageRead() {
        val session = testSession()
        val api = FakeApi().onMethod("units/$FAMILY_ID", "PATCH", gson.toJson(session.me.units.first()))
            .on("families/$FAMILY_ID/usage", """{"detail":"unavailable"}""", statusCode = 503)
        try {
            val vm = compose.loggedInTestViewModel(api.repository(), session)
            var finished = false
            var failure: Throwable? = null
            compose.runOnIdle { vm.viewModelScope.launch {
                failure = runCatching { vm.saveFamilySetting(FAMILY_ID, com.dossiermd.data.UnitUpdate(digest_email_enabled = true), true) { it.digest_email_enabled } }.exceptionOrNull()
                finished = true
            } }
            compose.waitForSessionCondition { finished }
            assertTrue(failure != null)
            assertTrue(api.requests.contains("GET families/$FAMILY_ID/usage"))
            assertFalse((vm.auth as AuthState.LoggedIn).session.usage?.digest_email_enabled ?: false)
        } finally { api.stop() }
    }
    @Test fun differentFamilyControlsWaitForThePreviousUsageConfirmation() {
        val session = testSession()
        val held = ControlledResponse()
        val reads = java.util.concurrent.atomic.AtomicInteger()
        val api = FakeApi().onMethod("units/$FAMILY_ID", "PATCH", gson.toJson(session.me.units.first()))
            .onMethodResponse("families/$FAMILY_ID/usage", "GET") {
                if (reads.incrementAndGet() == 1) held.respond("""{"digest_email_enabled":true,"hide_past_reminders":true}""")
                else okhttp3.mockwebserver.MockResponse().setHeader("Content-Type", "application/json")
                    .setBody("""{"digest_email_enabled":true,"hide_past_reminders":false}""")
            }
        try {
            val vm = compose.loggedInTestViewModel(api.repository(), session)
            var done = false
            compose.runOnIdle { vm.viewModelScope.launch {
                vm.saveFamilySetting(FAMILY_ID, com.dossiermd.data.UnitUpdate(digest_email_enabled = true), true) { it.digest_email_enabled }
            } }
            compose.waitForSessionCondition { held.isPending }
            compose.runOnIdle { vm.viewModelScope.launch {
                vm.saveFamilySetting(FAMILY_ID, com.dossiermd.data.UnitUpdate(hide_past_reminders = false), false) { it.hide_past_reminders }
                done = true
            } }
            compose.waitForIdle()
            assertEquals(1, api.requests.count { it == "PATCH units/$FAMILY_ID" })
            held.release()
            compose.waitForSessionCondition { done }
            val usage = (vm.auth as AuthState.LoggedIn).session.usage!!
            assertTrue(usage.digest_email_enabled)
            assertFalse(usage.hide_past_reminders)
        } finally { held.release(); api.stop() }
    }

    @Test fun offlineDoesNotQueueAccountSettingsAsMedicalCaptures() {
        val api = FakeApi()
        try {
            val vault = com.dossiermd.data.offline.OfflineVault(tmp.newFolder()) { javax.crypto.spec.SecretKeySpec(ByteArray(32) { 7 }, "AES") }
            val repo = api.repository(vault = vault)
            val session = testSession()
            val vm = compose.loggedInTestViewModel(repo, session)
            // The tokenless harness restore clears the vault; activate its owner afterwards.
            vault.setActiveScope(session.me.id, session.activeFamilyId)
            val queue = checkNotNull(repo.offlineQueue())
            assertTrue(compose.runSessionIo { queue.snapshot().isEmpty() })
            compose.runOnIdle { OfflineState.markOffline(null) }
            var refused = false
            compose.runOnIdle { vm.viewModelScope.launch {
                refused = runCatching { vm.saveSettingsProfile(ProfileUpdate(unit_system = "imperial"), "imperial") { it.unit_system ?: "metric" } }.isFailure
            } }
            compose.waitForSessionCondition { refused }
            assertTrue(compose.runSessionIo { queue.snapshot().isEmpty() })
            assertFalse(api.requests.contains("PATCH me"))
        } finally { OfflineState.markOnline(); api.stop() }
    }

}
