package com.dossiermd.ui.screens

import com.dossiermd.ui.KEYED_WRITE_UNKNOWN
import com.dossiermd.ui.SessionHarnessCleanupRule
import com.dossiermd.ui.retryUnknownWrite
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.*
import com.dossiermd.ui.help.HelpScreen
import com.dossiermd.ui.help.helpArticle
import com.dossiermd.ui.theme.ThemeMode
import com.dossiermd.ui.theme.Tone
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class OperationalListsRedesignTest {
    @get:org.junit.Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val invitePath = "units/$FAMILY_ID/invitations"
    private var previousTimeZone: String? = null
    private val members = """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true,"user_id":"user-1"},{"id":"mem-2","display_name":"Maya Ellison","user_id":"user-2"},{"id":"mem-3","display_name":"Iris Ellison"},{"id":"mem-4","display_name":"Shared relative","linked_unit_name":"Another family"}]"""
    private val invitation = """{"id":"invite-1","family_id":"$FAMILY_ID","email":"sam@example.com","role":"viewer","status":"pending","created_at":"2026-09-01T10:00:00Z","expires_at":"2030-10-01T10:00:00Z"}"""
    private val devices = """[{"id":"this","label":"Pixel phone","platform":"android","current":true,"created_at":"2026-08-01T10:00:00Z","last_seen_at":"2026-09-08T10:00:00Z"},{"id":"other","label":"Family laptop browser","platform":"web","current":false,"created_at":"2026-08-01T10:00:00Z","last_seen_at":"2026-09-07T10:00:00Z","last_ip":"192.0.2.4"}]"""
    private val event = """{"id":"event-1","member_id":"mem-1","event_type":"measurement","title":"Blood pressure reminder","scheduled_for":"2026-09-12","scheduled_time":"08:30","status":"scheduled","recurrence_interval":1,"recurrence_unit":"day","reminder_days_before":0,"created_at":"2026-09-01T10:00:00Z"}"""
    @Before fun setup() {
        ActivePerson.memberId = null
        // `import-list-redesign-dark` captures a clock ("HTTP 503 · 11:55 PM") rendered from a fixed
        // UTC instant through displayZone(), which falls back to the HOST's default zone. Recording
        // on a BST machine wrote "12:55 AM" into the committed golden while CI (UTC) renders
        // "11:55 PM" — a one-hour drift too small for Roborazzi's 1% threshold to catch. Pin the
        // zone so the golden is the same on every machine (the ApiKeySuccessParityTest precedent).
        previousTimeZone = DateFormatPrefs.timeZone
        DateFormatPrefs.timeZone = "UTC"
        api = FakeApi().on("$base/members", members).on("$base/usage", """{"hide_past_reminders":true}""")
            .on("$base/health-sources", """[{"id":"source-1","member_id":"mem-1","kind":"health_connect","label":"Samsung Health — imported historical readings","reading_count":240,"last_synced_at":"2026-09-07T10:00:00Z"}]""")
            .on("$base/memberships", """[{"user_id":"user-1","display_name":"Robert Ellison","email":"robert@example.com","role":"owner","is_self":true,"member_id":"mem-1"},{"user_id":"user-2","display_name":"Maya Ellison","email":"maya.long.address@example.com","role":"member","is_self":false,"member_id":"mem-2"}]""")
            .on(invitePath, "[$invitation]").on("me/devices", devices)
            .on("$base/events", "[$event]")
            .on("$base/supplements", """[{"id":"dose-1","member_id":"mem-1","kind":"medication","name":"Metformin","active":true,"frequency":"twice_daily","reminder_times":["08:00","20:00"],"reminder_event_id":"dose-event"}]""")
            .on("$base/treatment-cycles", """[{"id":"treatment-1","member_id":"mem-1","regimen":"Infusion course","started_on":"2026-08-01","cycle_length_days":21,"status":"active","reminders_event_id":"treatment-event"}]""")
            // A reminder's preview lives on its OWN row now, keyed by event_id/supplement_id —
            // an unlinked notification (the pre-fix fixture) would never surface anywhere, which is
            // the correct behaviour for a notification the server never tied to a schedule, but every
            // real reminder notification carries one of these ids, so tie this one to "event-1"
            // (the "Blood pressure reminder" measurement event below) to exercise that path.
            .on("$base/notifications", """[{"id":"notice-1","kind":"reminder","title":"Time to log a reading","member_name":"Robert","read":false,"scheduled_for":"2026-09-12","event_id":"event-1"}]""")
    }
    @After fun teardown() { ActivePerson.clear(); DateFormatPrefs.timeZone = previousTimeZone; api.stop() }

    private val PREVIEW = """{"run_id":"run-1","member_id":"mem-2","format":"csv","detection":"explicit","filename":"import-test.csv","rows":3,"staged":3,"duplicates":0,"skipped":0,"truncated":0,"rejected":[],"normalised_units":{},"series":[],"warnings":[],"errors":[],"limits":{"max_import_rows":50000,"max_parse_rows":200000,"max_upload_mb":25},"expires_at":"2026-09-19T00:00:00Z"}"""

    @Test fun importLightShowsRealParsersAndConnectedRoutes() {
        // The header's active person is the ONE target for the whole page now — the
        // upload card, "Registered sources" and "Recent imports" all read Maya's name, not the
        // signed-in Robert's.
        var documents = false; var integrations = false
        val vm = compose.loggedInTestViewModel(api.repository())
        compose.runOnIdle { ActivePerson.memberId = "mem-2" }
        compose.renderScreen { ImportDataScreen(vm, testSession(), { documents = true }, { integrations = true }) }
        compose.awaitText("Generic CSV")
        compose.onNodeWithText("More · Data", substring = false, ignoreCase = true).assertExists()
        compose.awaitText("Importing for Maya Ellison — bring readings in from a file you already have. The sources and history below are Maya Ellison's too.")
        compose.capture("import-list-redesign")
        compose.onNodeWithText("Lab report PDF").performScrollTo().performClick()
        compose.onNodeWithText("Integrations").performScrollTo().performClick()
        Assert.assertTrue(documents && integrations)
    }
    @Test fun importDarkKeepsFailedSourceReadDistinctFromEmpty() {
        api.on("$base/health-sources", "{}", 503)
        val attemptedAt = java.time.Instant.parse("2026-09-10T23:55:00Z").toEpochMilli()
        val vm = testViewModel(api.repository())
        compose.renderScreen(theme = ThemeMode.DARK) {
            ImportDataScreen(vm, testSession(), now = { attemptedAt })
        }
        compose.awaitText("Registered sources could not be loaded")
        compose.onNodeWithText("Generic CSV").assertExists()
        compose.onNodeWithText("Manage in Health Connect").assertExists()
        compose.onNodeWithText("Registered sources could not be loaded").assertExists()
        compose.onAllNodesWithText("Registered sources", substring = false)
            .filter(hasClickAction())
            .assertCountEquals(0)
        compose.onAllNodesWithText("Try again", substring = false).assertCountEquals(1)
        compose.onNodeWithText("Try again", substring = false).performScrollTo()
        compose.onNodeWithText("Integrations").assertIsDisplayed()
        val diagnostic = "HTTP 503 · ${fmtTime(java.time.Instant.ofEpochMilli(attemptedAt).atZone(displayZone()).toLocalTime())}"
        compose.onAllNodesWithText(diagnostic, substring = false).assertCountEquals(1)
        compose.onNodeWithText(diagnostic, substring = false).performScrollTo().assertIsDisplayed()
        compose.capture("import-list-redesign-dark")
    }
    @Test fun importLargeTextRetainsFailedRemoval() {
        api.on("$base/health-sources/source-1", "{}", 503)
        val vm = testViewModel(api.repository())
        compose.renderScreen(fontScale = 2f) { ImportDataScreen(vm, testSession()) }
        // The header's independent roster read must settle before choosing a scroll offset.
        compose.awaitText("Importing for Robert Ellison")
        compose.awaitText("Registered sources")
        compose.onNodeWithText("Registered sources").performScrollTo().performClick()
        // RECENT IMPORTS has no fixture, so it settles into its failed-read card — but it settles
        // on its own schedule, and this capture caught it once settled and once still a skeleton.
        // Wait for the state the golden is meant to show; a frame that flips with no change to the
        // screen behind it is the one signal reviewers are told to trust, spent on noise. Wait
        // BEFORE scrolling: that card sits above the row, and settling after the scroll changed
        // its height and moved the row, so the capture's offset depended on which came first.
        compose.awaitText("Couldn't load this list")
        compose.onNodeWithText("Samsung Health — imported historical readings").performScrollTo()
        compose.capture("import-list-redesign-large-text")
        compose.onNodeWithText("Remove Samsung Health — imported historical readings").performScrollTo().performClick()
        compose.awaitText("Couldn't remove Samsung Health — imported historical readings. Try again.")
        compose.shows("Samsung Health — imported historical readings")
    }
    @Test fun importViewerAndDisabledFileIntegrationCannotLaunch() {
        val session = androidx.compose.runtime.mutableStateOf(testSession(role = "viewer"))
        val vm = testViewModel(api.repository())
        compose.renderScreen { ImportDataScreen(vm, session.value) }
        compose.onNodeWithText("Generic CSV").assertDoesNotExist()
        compose.runOnIdle { session.value = testSession().copy(featureFlags = mapOf("integration_file_import" to false)) }
        compose.awaitText("File import isn't enabled.")
        compose.onNodeWithText("Generic CSV").assertDoesNotExist()
        Assert.assertTrue(api.requests.none { it.startsWith("POST") })
    }
    @Test fun eachParserStagesADryRunForTheActivePersonAndCancelDoesNotWrite() {
        val file = java.io.File.createTempFile("import-test", ".csv", org.robolectric.RuntimeEnvironment.getApplication().cacheDir)
        file.writeText("date,weight\n2026-09-01,71\n")
        var picked: android.net.Uri? = android.net.Uri.fromFile(file)
        var pendingRequestCode: Int? = null
        val owner = object : androidx.activity.result.ActivityResultRegistryOwner {
            override val activityResultRegistry = object : androidx.activity.result.ActivityResultRegistry() {
                override fun <I, O> onLaunch(requestCode: Int, contract: androidx.activity.result.contract.ActivityResultContract<I, O>, input: I, options: androidx.core.app.ActivityOptionsCompat?) { pendingRequestCode = requestCode }
            }
        }
        api.on("$base/measurements/import/preview", PREVIEW)
        val vm = compose.loggedInTestViewModel(api.repository())
        compose.runOnIdle { ActivePerson.memberId = "mem-2" }
        try {
            compose.renderScreen { androidx.compose.runtime.CompositionLocalProvider(androidx.activity.compose.LocalActivityResultRegistryOwner provides owner) { ScreenColumn("Import") { ImportFromFileCard(vm, testSession()) } } }
            IMPORT_FORMATS.forEachIndexed { index, (key, label) ->
                compose.onNodeWithText(label).performScrollTo().performClick()
                compose.runOnIdle { owner.activityResultRegistry.dispatchResult(pendingRequestCode!!, picked) }
                // ViewModel IO completion resumes on Android's main looper, independently of
                // the v2 Compose scheduler. Pump both rather than polling a snapshot alone.
                try {
                    compose.waitUntilShowing(5000) { compose.waitForIdle(); !vm.importing }
                } catch (failure: androidx.compose.ui.test.ComposeTimeoutException) {
                    throw AssertionError("Parser $key stuck: importing=${vm.importing}, message=${vm.importMessage}, requests=${api.requests}", failure)
                }
                Assert.assertEquals("Import result: ${vm.importMessage}; requests: ${api.requests}", index + 1, api.requestBodies.count { it.second == "$base/measurements/import/preview" })
                val body = api.requestBodies.last { it.second == "$base/measurements/import/preview" }.third
                // The header's active person is the target, not the signed-in one: the card
                // states it and offers the override chips (resolveImportMemberId).
                Assert.assertTrue(body.contains("mem-2") && !body.contains("mem-1") && body.contains(key))
                // Nothing is written yet — the staged run waits in its dialog. Dismiss it so the
                // next parser row is reachable.
                compose.awaitText("3 new reading(s) ready to import")
                compose.onNodeWithText("Cancel").performClick()
                compose.waitUntilShowing(5000) { compose.waitForIdle(); vm.importPreview == null }
            }
            picked = null
            compose.onNodeWithText("Generic CSV").performScrollTo().performClick()
            compose.runOnIdle { owner.activityResultRegistry.dispatchResult(pendingRequestCode!!, picked) }
            compose.waitForIdle()
            Assert.assertEquals(
                IMPORT_FORMATS.size,
                api.requests.count { it == "POST $base/measurements/import/preview" },
            )
            // A dry run writes nothing: the commit endpoint was never called.
            Assert.assertTrue(api.requests.none { it.contains("/commit") })
        } finally { file.delete() }
    }

    @Test fun usersLightInviteFailureKeepsEmailAndRestrictsAdminRoles() {
        val repo = api.repository()
        compose.renderScreen { UsersScreen(repo, testSession(role = "admin")) }
        compose.awaitText("Maya Ellison")
        compose.awaitText("sam@example.com")
        compose.waitForIdle()
        compose.capture("users-list-redesign")
        compose.onNodeWithText("Invite").performClick()
        compose.awaitText("Invite someone")
        compose.onNode(hasText("Owner") and hasAnyAncestor(isDialog())).assertDoesNotExist()
        compose.onNodeWithText("Shared relative").assertDoesNotExist()
        compose.awaitText("Iris Ellison")
        compose.onNodeWithText("Email").performTextInput("new@example.com")
        api.on(invitePath, "{}", 503)
        compose.onNodeWithText("Send invite").performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onAllNodesWithText(KEYED_WRITE_UNKNOWN, substring = false)
            .assertCountEquals(1)
        compose.onNodeWithText("new@example.com").assertExists()
        compose.onNodeWithText("New person").assertExists()
        compose.onNode(hasText("Can edit") and hasAnyAncestor(isDialog())).assertExists()
        compose.onNode(hasText("Admin") and hasAnyAncestor(isDialog())).assertExists()
        compose.onNode(hasText("View only") and hasAnyAncestor(isDialog())).assertExists()
        compose.onNode(hasText("Owner") and hasAnyAncestor(isDialog())).assertDoesNotExist()
        compose.onNodeWithText("Iris Ellison").assertExists()
        compose.onNodeWithText("Shared relative").assertDoesNotExist()
        compose.captureDialog("users-invite-error-redesign")
        // A fresh create answers with the invitation it made, raw token included (a tokenless
        // answer is a replay of an earlier attempt, which the page words differently).
        api.on(invitePath, invitation.replace("invite-1", "invite-2").replace("sam@example.com", "new@example.com")
            .replace("\"viewer\"", "\"member\"").replace("}", ""","token":"raw-invite-token"}"""))
        compose.retryUnknownWrite()
        // The shared invite result opens with the fresh link (the token rides the fragment).
        compose.awaitText("Invite created")
        compose.awaitText("accept-invite#token=raw-invite-token")
        val writes = api.requestBodies.filter { it.first == "POST" && it.second == invitePath }
        Assert.assertEquals(2, writes.size)
        Assert.assertEquals(writes[0].third, writes[1].third)
        writes.forEach { (_, _, request) ->
            val body = com.google.gson.JsonParser.parseString(request).asJsonObject
            Assert.assertEquals("new@example.com", body["email"].asString)
            Assert.assertEquals("member", body["role"].asString)
            Assert.assertTrue(body["member_id"] == null || body["member_id"].isJsonNull)
        }
    }
    @Test fun usersDismissClearsErrorAndAccountChangeDisposesActiveInvite() {
        val session = androidx.compose.runtime.mutableStateOf(testSession(role = "admin"))
        val repo = api.repository()
        compose.renderScreen { UsersScreen(repo, session.value) }
        compose.awaitText("Maya Ellison")

        compose.onNodeWithText("Invite").performClick()
        compose.onNodeWithText("Email").performTextInput("dismissed@example.com")
        api.on(invitePath, "{}", 503)
        compose.onNodeWithText("Send invite").performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("Cancel").performClick()
        compose.onNodeWithText("Leave form").performClick()

        compose.onNodeWithText("Manage access", substring = true).performScrollTo().performClick()
        compose.onAllNodesWithText("Maya Ellison").onLast().performScrollTo().performClick()
        compose.onNode(isDialog()).assertExists()
        compose.onAllNodesWithText(KEYED_WRITE_UNKNOWN, substring = false)
            .assertCountEquals(0)
        compose.onNodeWithText("dismissed@example.com").assertDoesNotExist()
        compose.onNodeWithText("Done").performClick()

        // Leaving held the unresolved attempt (hidden, never erased): reopening
        // shows the same frozen draft and its Retry, not a blank form.
        compose.onNodeWithText("Invite").performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("dismissed@example.com").assertExists()

        api.on("$base/memberships", """[{"user_id":"other-user","display_name":"Replacement account","email":"other@example.com","role":"admin","is_self":true,"member_id":"mem-1"}]""", bodyDelayMs = 2_500)
        api.on(invitePath, "[]", bodyDelayMs = 2_500)
        api.on("$base/members", """[{"id":"mem-1","display_name":"Replacement account","is_self":true,"user_id":"other-user"}]""", bodyDelayMs = 2_500)
        compose.runOnIdle {
            session.value = session.value.copy(
                me = session.value.me.copy(id = "other-user"),
            )
        }

        compose.onAllNodes(isDialog()).assertCountEquals(0)
        compose.onNodeWithText("Invite someone").assertDoesNotExist()
        compose.onNodeWithText("dismissed@example.com").assertDoesNotExist()
        compose.onAllNodesWithText(KEYED_WRITE_UNKNOWN, substring = false)
            .assertCountEquals(0)
        compose.onNodeWithText("Maya Ellison").assertDoesNotExist()
        compose.onNodeWithText("Replacement account").assertDoesNotExist()
    }

    @Test fun usersDarkProfileNavigationAndFailedRoleChange() {
        var person: String? = null
        val repo = api.repository()
        compose.renderScreen(theme = ThemeMode.DARK) { UsersScreen(repo, testSession(), { person = it }) }
        compose.awaitText("Maya Ellison")
        compose.awaitText("sam@example.com")
        compose.waitForIdle()
        compose.capture("users-list-redesign-dark")
        compose.onNodeWithText("Maya Ellison").performClick()
        Assert.assertEquals("mem-2", person)
        compose.onNodeWithText("Manage access", substring = true).performScrollTo().performClick()
        compose.onAllNodesWithText("Maya Ellison").onLast().performScrollTo().performClick()
        api.on("$base/memberships/user-2", "{}", 503)
        compose.onNodeWithText("View only").performClick()
        compose.awaitText("Could not save this change. Try again.")
        compose.onNode(isDialog()).assertExists()
    }
    @Test fun usersLargeTextResendAndConfirmedCancelUseCorrectInvite() {
        val repo = api.repository()
        compose.renderScreen(fontScale = 2f) { UsersScreen(repo, testSession()) }
        compose.awaitText("sam@example.com")
        compose.awaitText("Maya Ellison")
        compose.waitForIdle()
        compose.capture("users-list-redesign-large-text")
        compose.onNodeWithText("sam@example.com").performScrollTo().performClick()
        api.on("$invitePath/invite-1/resend", invitation)
        compose.onNodeWithText("Resend").performClick()
        // A resend opens the shared invite result; Done returns to the list.
        compose.awaitText("Invite created")
        compose.onNodeWithText("Done").performClick()
        compose.onNodeWithText("sam@example.com").performScrollTo().performClick()
        compose.onNodeWithText("Cancel invitation").performClick()
        compose.onNodeWithText("Keep").performClick()
        Assert.assertTrue(api.requests.none { it == "DELETE $invitePath/invite-1" })
        compose.onNodeWithText("sam@example.com").performScrollTo().performClick()
        compose.onNodeWithText("Cancel invitation").performClick()
        compose.onNodeWithText("Cancel invitation").performClick()
        compose.awaitText("Invitation cancelled.")
        Assert.assertEquals(1, api.requests.count { it == "DELETE $invitePath/invite-1" })
    }
    /** A Users action the network never answers must free its dialog. Every act() dialog gates
     *  its exits on busy, and act() ran unbounded, so a cancel that never came back held "Keep"
     *  and the dismiss request shut for as long as the link stayed up. At the form deadline the
     *  dialog says the outcome is unknown and can be left. */
    @Test fun aUsersActionThatNeverAnswersFreesItsDialog() {
        val repo = api.repository()
        val raw = repo.rawApi
        val cancels = java.util.concurrent.atomic.AtomicInteger()
        repo.rebindApi(object : com.dossiermd.data.ApiService by raw {
            override suspend fun cancelInvitation(familyId: String, invitationId: String) {
                cancels.incrementAndGet()
                kotlinx.coroutines.awaitCancellation()
            }
        })
        compose.renderScreen { UsersScreen(repo, testSession()) }
        compose.awaitText("sam@example.com")
        compose.onNodeWithText("sam@example.com").performScrollTo().performClick()
        compose.onNodeWithText("Cancel invitation").performClick()
        compose.onNodeWithText("Cancel invitation").performClick()
        compose.waitUntilShowing(10_000) { cancels.get() == 1 }

        compose.advanceVirtualTime(com.dossiermd.data.offline.OfflinePolicy.FORM_WRITE_DEADLINE_MS - 2_000)
        compose.onNodeWithText("Keep").assertIsNotEnabled()

        compose.advanceVirtualTime(4_000)
        compose.waitUntilShowing(10_000) { compose.countOf(UNCONFIRMED_WRITE_MESSAGE) > 0 }
        compose.onNodeWithText("Keep").assertIsEnabled().performClick()
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        Assert.assertEquals(1, cancels.get())
    }
    @Test fun viewerNeverFetchesInvitationsOrOffersManagement() {
        val repo = api.repository()
        compose.renderScreen { UsersScreen(repo, testSession(role = "viewer")) }
        compose.awaitText("Maya Ellison")
        compose.onNodeWithText("Invite").assertDoesNotExist()
        compose.onNodeWithText("Manage access").assertDoesNotExist()
        Assert.assertTrue(api.requests.none { it.contains("invitations") })
    }
    @Test fun invitationExpiryUsesStrictActualBoundary() {
        val now = java.time.Instant.parse("2026-09-08T10:00:00Z")
        Assert.assertFalse(inviteExpired(now.toString(), now))
        Assert.assertTrue(inviteExpired(now.minusSeconds(1).toString(), now))
        Assert.assertFalse(inviteExpired("malformed", now))
    }
    // Tone comes from the actual role, never from is_self, so who holds the most access
    // reads at a glance instead of every row sharing one muted "you" pill.
    @Test fun roleToneIsKeyedOnTheActualRoleNotSelf() {
        Assert.assertEquals(Tone.SAGE, roleTone("owner"))
        Assert.assertEquals(Tone.OCHRE, roleTone("admin"))
        Assert.assertEquals(Tone.STEEL, roleTone("member"))
        Assert.assertEquals(Tone.MUTED, roleTone("viewer"))
        Assert.assertEquals(Tone.MUTED, roleTone("unknown-role"))
    }

    @Test fun helpLightCuratedRecoveryAndFullBrowseAreLive() {
        compose.renderScreen { HelpScreen({}) }
        compose.capture("help-list-redesign")
        compose.onNodeWithText(helpArticle("recovery-and-access")!!.title).performScrollTo().performClick()
        compose.shows(helpArticle("recovery-and-access")!!.title)
        compose.onNodeWithContentDescription("Back").performClick()
        compose.onNodeWithText("Browse all topics").performScrollTo().performClick()
        compose.onNodeWithText("Getting started", ignoreCase = true).assertExists()
    }
    @Test fun helpDarkSearchReturnsWithQueryAndVotesOnce() {
        val votes = mutableListOf<Pair<String, Boolean>>()
        compose.renderScreen(theme = ThemeMode.DARK) { HelpScreen({}, { slug, vote -> votes.add(slug to vote) }) }
        compose.onNodeWithText("Search help").performTextInput("How encryption works")
        compose.onAllNodesWithText("How encryption works").onLast().performClick()
        compose.capture("help-article-redesign-dark")
        compose.onNodeWithText("👍 Yes").performScrollTo().performClick()
        compose.awaitText("Thanks for your feedback.")
        Assert.assertEquals(listOf("how-encryption-works" to true), votes)
        compose.onNodeWithContentDescription("Back").performClick()
        compose.onNodeWithText("Search help").assertTextContains("How encryption works")
    }
    @Test fun helpLargeTextGatesArticlesAndUsesActualSupportRoute() {
        var route: String? = null
        compose.renderScreen(fontScale = 2f) { HelpScreen({ route = it }, isRouteEnabled = { it != "documents" && it != "genetics" }) }
        compose.capture("help-list-redesign-large-text")
        compose.onNodeWithText("Browse all topics").performScrollTo().performClick()
        compose.onNodeWithText(helpArticle("genetics")!!.title).assertDoesNotExist()
        compose.onNodeWithText("Contact support").performScrollTo().performClick()
        Assert.assertEquals("support", route)
    }

    @Test fun devicesLightRevokeFailureRetainsDeviceAndRetryUsesExactId() {
        api.on("me/devices/other/revoke", "{}", 503)
        val vm = compose.loggedInTestViewModel(api.repository())
        compose.renderScreen { DevicesScreen(vm) }
        compose.awaitText("Family laptop browser")
        compose.capture("devices-list-redesign")
        compose.onNodeWithText("Family laptop browser").performClick()
        compose.onNodeWithText("Sign out").performClick()
        compose.awaitText("Could not sign out the device. Try again.")
        compose.onNode(isDialog()).assertExists()
        api.on("me/devices/other/revoke", "{}")
        compose.onNodeWithText("Sign out").performClick()
        compose.awaitText("Device signed out.")
        Assert.assertEquals(2, api.requests.count { it == "POST me/devices/other/revoke" })
    }
    @Test fun devicesDarkCancelAllDoesNotRevokeAndSseRefreshes() {
        val vm = compose.loggedInTestViewModel(api.repository())
        compose.renderScreen(theme = ThemeMode.DARK) { DevicesScreen(vm) }
        compose.awaitText("Family laptop browser")
        compose.capture("devices-list-redesign-dark")
        compose.onNodeWithText("Sign out everywhere").performClick()
        compose.onNodeWithText("Cancel").performClick()
        Assert.assertTrue(api.requests.none { it == "POST me/devices/revoke-all" })
        api.on("me/devices", devices.replace("Family laptop browser", "Renamed browser"))
        compose.runOnIdle { DevicesRefresh.bump() }
        compose.awaitText("Renamed browser")
    }
    @Test fun devicesLargeTextKeepsActualUnknownPlatform() {
        api.on("me/devices", devices.replace("Family laptop browser", "A long personal workstation browser label").replace("\"web\"", "null"))
        val vm = compose.loggedInTestViewModel(api.repository())
        compose.renderScreen(fontScale = 2f) { DevicesScreen(vm) }
        compose.awaitText("A long personal workstation browser label")
        compose.capture("devices-list-redesign-large-text")
        compose.onNodeWithText("A long personal workstation browser label").performScrollTo().performClick()
        compose.shows("Unknown platform")
    }

    @Test fun remindersLightSourceSchedulesNavigateToActualPerson() {
        var regimen: String? = null; var treatment: String? = null; var calendar: String? = null
        val repo = api.repository()
        compose.renderScreen { RemindersScreen(repo, testSession(), onOpenRegimen = { regimen = it },
            onOpenTreatments = { treatment = it }, onOpenCalendar = { calendar = it }) }
        compose.awaitText("Metformin")
        compose.awaitText("Infusion course")
        compose.awaitText("Time to log a reading")
        compose.capture("reminders-list-redesign")
        compose.onNodeWithText("Go to calendar to add an event").performClick()
        compose.onNodeWithText("Go to medications to add an item").performClick()
        Assert.assertEquals("mem-1", calendar); Assert.assertEquals("mem-1", regimen)
        compose.onNodeWithText("Metformin").performClick()
        compose.onNodeWithText("Infusion course").performScrollTo().performClick()
        Assert.assertEquals("mem-1", regimen); Assert.assertEquals("mem-1", treatment)
        // The preview now sits inside the linked row's own (multi-line) subtitle rather than
        // being the whole text of an isolated node — substring, not exact, match.
        compose.onNodeWithText("Time to log a reading", substring = true).performScrollTo().assertExists()
    }
    @Test fun remindersDarkViewerRetainsAgendaWithoutWrites() {
        val repo = api.repository()
        compose.renderScreen(theme = ThemeMode.DARK) { RemindersScreen(repo, testSession(role = "viewer")) }
        compose.awaitText("Metformin")
        compose.capture("reminders-list-redesign-dark")
        compose.onNodeWithText("Add").assertDoesNotExist()
        compose.onNodeWithText("Blood pressure reminder").performClick()
        compose.onNodeWithText("Edit").assertDoesNotExist()
        Assert.assertTrue(api.requests.none { it.startsWith("POST") })
    }
    @Test fun remindersLargeTextFailureStaysOpenThenResolvesExactlyOnce() {
        val repo = api.repository(); var changed = 0
        api.on("$base/events/event-1/resolve", "{}", 503)
        compose.renderScreen(fontScale = 2f) { RemindersScreen(repo, testSession(), { changed++ }, todayDate = java.time.LocalDate.of(2026, 9, 8)) }
        compose.awaitText("Metformin")
        compose.awaitText("Blood pressure reminder")
        compose.awaitText("Infusion course")
        compose.capture("reminders-list-redesign-large-text")
        compose.onNodeWithText("Blood pressure reminder").performScrollTo().performClick()
        compose.onNodeWithText("Cancel event").performScrollTo().performClick()
        compose.onNodeWithText("This occurrence").performScrollTo().performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNode(isDialog()).assertExists()
        Assert.assertEquals(0, changed)
        api.on("$base/events/event-1/resolve", event.replace("scheduled\"", "cancelled\""))
        compose.retryUnknownWrite()
        compose.waitUntilShowing(10_000) { changed == 1 }
        Assert.assertEquals(2, api.requests.count { it == "POST $base/events/event-1/resolve" })
    }
    @Test fun reminderCreateFailureRetainsFormAndRetryUsesSameMetric() {
        val repo = api.repository(); var changed = 0
        compose.renderScreen { RemindersScreen(repo, testSession(), { changed++ }, todayDate = java.time.LocalDate.of(2026, 9, 8)) }
        compose.awaitText("Metformin")
        compose.onNodeWithText("Add").performClick()
        compose.onNodeWithText("Add a reminder").assertExists()
        api.on("$base/events", "{}", 503)
        compose.onNodeWithText("Save").performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNode(isDialog()).assertExists()
        Assert.assertEquals(0, changed)
        compose.captureDialog("reminders-create-error")
        api.on("$base/events", "[$event]")
        api.onMethod("$base/events", "POST", event)
        compose.retryUnknownWrite()
        compose.waitUntilShowing(10_000) { changed == 1 }
        val writes = api.requestBodies.filter { it.first == "POST" && it.second == "$base/events" }
        Assert.assertEquals(2, writes.size)
        Assert.assertEquals(writes[0].third, writes[1].third)
    }

}
