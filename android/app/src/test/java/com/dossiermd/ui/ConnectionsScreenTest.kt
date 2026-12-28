package com.dossiermd.ui

import androidx.compose.ui.test.hasAnyAncestor
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.assertWidthIsEqualTo
import androidx.compose.ui.test.isDialog
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onFirst
import androidx.compose.ui.test.onLast
import androidx.compose.ui.test.performTextInput
import androidx.compose.runtime.*
import androidx.compose.ui.unit.dp
import org.junit.After
import org.junit.Assert
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * Regression coverage for the connections screen: nothing on this screen destroys a
 * connection or a link on a single tap any more, and the screen has a way
 * back.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class ConnectionsScreenTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val path = "units/$FAMILY_ID/connections"
    private val data = """[
      {"id":"c1","status":"pending","direction":"incoming","other_family_id":"fam-2","other_family_name":"Nguyen household"},
      {"id":"c2","status":"pending","direction":"outgoing","other_family_id":"fam-3","other_family_name":"Osei household"}
    ]"""

    @Before fun setup() { OfflineState.markOnline(); api = FakeApi().on(path, data).on("units/$FAMILY_ID/connection-code", """{"exists":false}""") }
    @After fun teardown() { api.stop(); OfflineState.markOnline() }

    @Test fun pendingIncomingRequestOffersConsentAndNoLinkedClaim() {
        compose.renderScreen { ConnectionsScreen(api.repository(), testSession()) }
        compose.awaitText("Nguyen household")
        compose.onNodeWithText("Accept").assertIsDisplayed()
        compose.onNodeWithText("Decline").assertIsDisplayed()
        Assert.assertEquals(0, compose.countOf("Linked"))
        Assert.assertFalse(api.requests.contains("GET families/$FAMILY_ID/connections/c1/links"))
    }

    @Test fun backChevronCallsOnBack() {
        val repo = api.repository()
        var backCount = 0
        compose.renderScreen { ConnectionsScreen(repo, testSession(), onBack = { backCount++ }) }
        compose.awaitText("Nguyen household")
        compose.onNodeWithContentDescription("Back").assertIsDisplayed().performClick()
        Assert.assertEquals(1, backCount)
    }

    @Test fun noBackChevronWhenOnBackOmitted() {
        val repo = api.repository()
        compose.renderScreen { ConnectionsScreen(repo, testSession()) }
        compose.awaitText("Nguyen household")
        Assert.assertEquals(0, compose.countOf("Back"))
    }

    private fun inDialog(text: String) = compose.onNode(hasText(text) and hasAnyAncestor(isDialog()))

    @Test fun decliningAnIncomingRequestNeedsConfirmation() {
        api.on(
            "connections/c1/reject",
            """{"id":"c1","status":"rejected","direction":"incoming","other_family_id":"fam-2","other_family_name":"Nguyen household"}""",
        )
        val repo = api.repository()
        compose.renderScreen { ConnectionsScreen(repo, testSession()) }
        compose.awaitText("Nguyen household")
        compose.onNodeWithText("Decline").performClick()
        // The tap opens a dialog; it must not have written yet.
        Assert.assertFalse(api.requests.contains("POST connections/c1/reject"))
        compose.onNodeWithText("Decline this connection request?").assertIsDisplayed()
        inDialog("Decline").performClick()
        compose.waitUntil(5_000) { api.requests.contains("POST connections/c1/reject") }
        // Declined, never revoked: the other family would read a revoke as a disconnect.
        Assert.assertFalse(api.requests.any { it.endsWith("/revoke") })
    }

    private fun openDisconnect() {
        api.on(path, """[{"id":"c1","status":"accepted","direction":"incoming","other_family_id":"fam-2","other_family_name":"Nguyen household"}]""")
        val repo = api.repository()
        compose.renderScreen { ConnectionsScreen(repo, testSession()) }
        compose.awaitText("Nguyen household")
        compose.onNodeWithText("Disconnect").performScrollTo().performClick()
        compose.awaitText("Disconnect from Nguyen household?")
    }

    private fun revokes() = api.requestUrls.filter { it.contains("/connections/c1/revoke") }

    // Twins: web DisconnectDialog.test.tsx ↔ iOS DisconnectDialogTests.
    @Test fun keepingTheirPeopleCanStillRevokeWhatYouShared() {
        api.onMethod("connections/c1/revoke", "POST", """{"id":"c1","status":"revoked"}""")
        openDisconnect()
        compose.onNodeWithContentDescription("Also revoke records you shared with Nguyen household").performScrollTo().performClick()
        compose.onNodeWithText("Keep & disconnect").performClick()
        compose.waitUntil(5_000) { revokes().isNotEmpty() }
        Assert.assertTrue(revokes().single(), revokes().single().endsWith(
            "/revoke?family_id=$FAMILY_ID&expected_status=accepted&mode=preserve&revoke_shares=true"))
    }

    @Test fun theDialogSaysWhatStaysAndWhatEndsInBothModes() {
        openDisconnect()
        fun expectConsequences() {
            compose.onNodeWithText("Records Nguyen household shared with you aren't affected — they stay until Nguyen household revokes them.").assertExists()
            compose.onNodeWithText("If you've set up emergency access with Nguyen household, it ends in both directions: grants are switched off, pending requests are cancelled, and emergency report links already released stop working.").assertExists()
            compose.onNodeWithContentDescription("Also revoke records you shared with Nguyen household").assertExists()
        }
        expectConsequences()
        compose.onNodeWithText("Remove from my tree").performScrollTo().performClick()
        expectConsequences()
        Assert.assertTrue(api.requests.all { it.startsWith("GET ") })
    }

    @Test fun aConnectionThatChangedIsReadAgainAndNeverSentTwice() {
        api.onMethod("connections/c1/revoke", "POST", """{"detail":{"code":"connection_changed","message":"This connection changed. Review it again."}}""", 409)
        openDisconnect()
        val reads = api.requests.count { it == "GET $path" }
        compose.onNodeWithText("Keep & disconnect").performClick()
        compose.awaitText("This connection changed. Review it again.")
        compose.onNodeWithText("Disconnect from Nguyen household?").assertDoesNotExist()
        compose.waitUntil(5_000) { api.requests.count { it == "GET $path" } > reads }
        Assert.assertEquals(1, revokes().size)
    }

    @Test fun aBusyConnectionKeepsTheChoices() {
        api.onMethod("connections/c1/revoke", "POST", """{"detail":"Connection is busy. Please try again."}""", 409)
        openDisconnect()
        compose.onNodeWithText("Remove from my tree").performScrollTo().performClick()
        inDialog("Disconnect").performClick()
        compose.waitUntil(5_000) { revokes().size == 1 }
        compose.settleFakeApi()
        inDialog("Connection is busy. Please try again.").assertIsDisplayed()
        inDialog("Disconnect").performClick()
        compose.waitUntil(5_000) { revokes().size == 2 }
        Assert.assertTrue(revokes().all { it.contains("mode=remove&revoke_shares=false") })
    }

    @Test fun aLostDisconnectAnswerClosesTheQuestionAndIsNeverResent() {
        api.onMethod("connections/c1/revoke", "POST", "<h1>Bad gateway</h1>", 502)
        openDisconnect()
        val reads = api.requests.count { it == "GET $path" }
        compose.onNodeWithText("Keep & disconnect").performClick()
        compose.awaitText(UNCONFIRMED_WRITE_MESSAGE)
        compose.onNodeWithText("Disconnect from Nguyen household?").assertDoesNotExist()
        compose.waitUntil(5_000) { api.requests.count { it == "GET $path" } > reads }
        Assert.assertEquals(1, revokes().size)
    }

    @Test fun onlySomeoneWhoCanLinkPeopleIsOfferedTheControls() {
        api.on(path, """[{"id":"c1","status":"accepted","direction":"incoming","other_family_id":"fam-2","other_family_name":"Nguyen household"}]""")
            .on("families/$FAMILY_ID/connections/c1/links", "[]")
            .on("families/$FAMILY_ID/members", "[]")
        var role by mutableStateOf("viewer")
        val repo = api.repository()
        compose.renderScreen { ConnectionsScreen(repo, testSession(role = role)) }
        for (reader in listOf("viewer", "member", "admin")) {
            compose.runOnIdle { role = reader }
            compose.settleFakeApi()
            compose.awaitText("Nguyen household")
            compose.onNodeWithText("People and access").performScrollTo().performClick()
            compose.awaitText("No people linked yet.")
            compose.settleFakeApi()
            Assert.assertEquals(reader, if (reader == "admin") 1 else 0, compose.countOf("Manage links"))
        }
    }

    @Test fun acceptingShowsWhatTheOtherFamilyWillSeeBeforeItWrites() {
        api.on(
            "connections/c1/accept",
            """{"id":"c1","status":"accepted","direction":"incoming","other_family_id":"fam-2","other_family_name":"Nguyen household"}""",
        )
        val repo = api.repository()
        compose.renderScreen { ConnectionsScreen(repo, testSession()) }
        compose.awaitText("Nguyen household")
        compose.onNodeWithText("Accept").performClick()
        compose.onNodeWithText("Connect with Nguyen household?").assertIsDisplayed()
        compose.onNodeWithText(connectionScopeText(ConnectionScopeStage.CONNECT)).assertExists()
        Assert.assertFalse(api.requests.contains("POST connections/c1/accept"))
        compose.onNodeWithText("Accept & connect").performClick()
        compose.waitUntil(5_000) { api.requests.contains("POST connections/c1/accept") }
    }

    @Test fun anAcceptWithoutAnAnswerNeverReadsAsAPlainFailure() {
        api.onMethod("connections/c1/accept", "POST", "<h1>Bad gateway</h1>", 502)
        val repo = api.repository()
        compose.renderScreen { ConnectionsScreen(repo, testSession()) }
        compose.awaitText("Nguyen household")
        compose.onNodeWithText("Accept").performClick()
        compose.onNodeWithText("Accept & connect").performClick()
        compose.waitUntil(20_000) { compose.countOf(UNCONFIRMED_WRITE_MESSAGE) > 0 }
        compose.onNodeWithText("Connect with Nguyen household?").assertIsDisplayed()
        // A refused second try does not say the first one failed.
        api.onMethod("connections/c1/accept", "POST", """{"detail":"This request is no longer pending."}""", 409)
        compose.onNodeWithText("Accept & connect").performClick()
        // Wait for the answer itself: the old message goes as soon as the second try is sent, and
        // Cancel does nothing while a try is on its way.
        compose.awaitText("This request is no longer pending.")
        Assert.assertEquals(0, compose.countOf(UNCONFIRMED_WRITE_MESSAGE))
        // Closing still reads the list again, because the first accept may have landed.
        val reads = api.requests.count { it == "GET $path" }
        compose.onNode(hasText("Cancel") and hasAnyAncestor(isDialog())).performClick()
        compose.waitUntil(20_000) { api.requests.count { it == "GET $path" } > reads }
    }

    @Test fun aBusyRefusalIsNotReadAsALostAnswer() {
        api.onMethod("connections/c1/accept", "POST", """{"detail":{"code":"restore_gate_busy","message":"Busy"}}""", 503)
        val repo = api.repository()
        compose.renderScreen { ConnectionsScreen(repo, testSession()) }
        compose.awaitText("Nguyen household")
        compose.onNodeWithText("Accept").performClick()
        compose.onNodeWithText("Accept & connect").performClick()
        compose.waitUntil(20_000) { compose.countOf(RESTORE_GATE_BUSY_MESSAGE) > 0 }
        Assert.assertEquals(0, compose.countOf(UNCONFIRMED_WRITE_MESSAGE))
    }

    @Test fun sendingARequestShowsTheNoticeBesideTheCodeField() {
        val repo = api.repository()
        compose.renderScreen { ConnectionsScreen(repo, testSession()) }
        compose.onNodeWithText("Connect with a relative").performScrollTo().performClick()
        compose.onNodeWithText("Send request").performScrollTo()
        compose.onNodeWithText(connectionScopeText(ConnectionScopeStage.CONNECT)).assertExists()
    }

    private fun openLinks(links: String) {
        api.on(path, """[{"id":"c1","status":"accepted","direction":"incoming","other_family_id":"fam-2","other_family_name":"Nguyen household"}]""")
            .on("families/$FAMILY_ID/connections/c1/links", links)
            .on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Robert Ellison"},{"id":"mem-2","display_name":"Maya Ellison"}]""")
        val repo = api.repository()
        compose.renderScreen { ConnectionsScreen(repo, testSession()) }
        compose.awaitText("Nguyen household")
        compose.onNodeWithText("People and access").performScrollTo().performClick()
        compose.settleFakeApi()
        compose.onNodeWithText("Manage links").performScrollTo().performClick()
        compose.settleFakeApi()
    }

    private val linkNotice = connectionScopeText(ConnectionScopeStage.LINK, "Nguyen household")

    @Test fun confirmingALinkTakesAPersonThenANoticeThenAConfirmation() {
        api.on("families/$FAMILY_ID/links/l1/confirm", "{}")
        openLinks("""[{"id":"l1","connection_id":"c1","status":"pending","a_family_id":"fam-2","a_member_id":"x1","a_member_name":"Linh Nguyen","a_member_birth_year":1961,"b_family_id":"$FAMILY_ID","suggested_member_id":"mem-1"}]""")
        fun writes() = api.requestBodies.filter { it.first == "POST" }
        // The first is the incoming proposal's chip; the propose form below lists the same people.
        compose.onAllNodesWithText("Maya Ellison").onFirst().performScrollTo().performClick()
        compose.waitForIdle()
        Assert.assertEquals("picking a person writes nothing", emptyList<Any>(), writes())
        compose.onNodeWithText("Confirm").performScrollTo().performClick()
        compose.onNodeWithText("Link “Linh Nguyen (born 1961)” to “Maya Ellison”?").assertIsDisplayed()
        compose.onNodeWithText(linkNotice).assertExists()
        Assert.assertEquals(emptyList<Any>(), writes())
        compose.onNodeWithText("Confirm link").performClick()
        compose.waitUntil(5_000) { writes().isNotEmpty() }
        Assert.assertEquals("families/$FAMILY_ID/links/l1/confirm", writes().single().second)
        Assert.assertEquals("""{"member_id":"mem-2"}""", writes().single().third)
    }

    @Test fun anOfferWithoutANameCanOnlyBeDismissed() {
        openLinks("""[{"id":"l1","connection_id":"c1","status":"pending","a_family_id":"fam-2","a_member_id":"x1","a_member_name":null,"b_family_id":"$FAMILY_ID"}]""")
        compose.onNodeWithText("Relative from Nguyen household").assertExists()
        compose.onNodeWithText(unreadableOfferNote("Nguyen household")).assertExists()
        compose.onNodeWithText("Confirm").assertDoesNotExist()
        compose.onNodeWithText("Dismiss").assertExists()
    }

    @Test fun proposingALinkShowsTheNoticeBeforeItWrites() {
        api.onMethod("families/$FAMILY_ID/connections/c1/links", "POST", "{}")
        openLinks("[]")
        compose.onNodeWithText("Maya Ellison").performScrollTo().performClick()
        compose.onNodeWithText("Nguyen household will see this person's name and birth year, and choose who it is in their family.").assertExists()
        compose.onNodeWithText("Propose link").performScrollTo().performClick()
        compose.onNodeWithText("Ask Nguyen household to link “Maya Ellison”?").assertIsDisplayed()
        compose.onNodeWithText(linkNotice).assertExists()
        Assert.assertFalse(api.requests.any { it.startsWith("POST") })
        compose.onAllNodesWithText("Propose link").onLast().performClick()
        compose.waitUntil(5_000) { api.requests.any { it.startsWith("POST") } }
        val sent = api.requestBodies.single { it.first == "POST" }
        Assert.assertEquals("families/$FAMILY_ID/connections/c1/links", sent.second)
        Assert.assertEquals("""{"member_id":"mem-2"}""", sent.third)
    }

    @Test fun cancellingASentRequestNeedsConfirmationNotAnArmedToggle() {
        api.on(
            "connections/c2/revoke",
            """{"id":"c2","status":"revoked","direction":"outgoing","other_family_id":"fam-3","other_family_name":"Osei household"}""",
        )
        val repo = api.repository()
        compose.renderScreen { ConnectionsScreen(repo, testSession()) }
        compose.awaitText("Osei household")
        compose.onNodeWithText("Cancel").performClick()
        // The old behaviour armed a silent "tap again to confirm" toggle with no dialog and no
        // stateDescription; the new one opens a named, dismissible confirm dialog instead.
        Assert.assertFalse(api.requests.contains("POST connections/c2/revoke"))
        compose.onNodeWithText("Cancel this connection request?").assertIsDisplayed()
        compose.onNodeWithText("Cancel request").performClick()
        compose.waitUntil(5_000) { api.requests.contains("POST connections/c2/revoke") }
        Assert.assertTrue(api.requestUrls.any { it.contains("/connections/c2/revoke?family_id=$FAMILY_ID&expected_status=pending&") })
    }

    @Test fun loadReadsMetadataWithoutMinting() {
        api.on("units/$FAMILY_ID/connection-code", """{"exists":false}""")
        val repo = api.repository()
        compose.renderScreen { ConnectionsScreen(repo, testSession()) }
        compose.waitUntil(5_000) { api.requests.contains("GET units/$FAMILY_ID/connection-code") }
        Assert.assertFalse(api.requests.contains("POST units/$FAMILY_ID/connection-code"))
    }

    @Test fun membersAndViewersNeverReadOrDisplayDiscovery() {
        var role by mutableStateOf("member")
        val repo = api.repository()
        compose.renderScreen { ConnectionsScreen(repo, testSession(role = role)) }
        compose.awaitText("Nguyen household")
        Assert.assertEquals(0, compose.countOf("Your connection code"))
        Assert.assertEquals(0, compose.countOf("Copy code"))
        compose.runOnIdle { role = "viewer" }
        compose.waitForIdle()
        Assert.assertFalse(api.requests.any { it.contains("connection-code") })
    }

    @Test fun createAndStopAreExplicitAndStopExplainsItsEffect() {
        val path = "units/$FAMILY_ID/connection-code"
        api.onMethod(path, "GET", """{"exists":false}""")
            .onMethod(path, "POST", """{"code":"DC1-0123-4567-89AB-CDEF-GHJK","expires_at":"2099-11-17T12:00:00Z"}""", 201)
            .onMethod(path, "DELETE", "", 204)
        val repo = api.repository()
        compose.renderScreen { ConnectionsScreen(repo, testSession()) }
        compose.onNodeWithText("Connect with a relative").performScrollTo().performClick()
        compose.awaitText("Create code")
        compose.waitUntil(5_000) { runCatching { compose.onNodeWithText("Create code").assertIsEnabled(); true }.getOrDefault(false) }
        compose.onNodeWithText("Create code").performScrollTo().performClick()
        compose.awaitText("DC1-0123-4567-89AB-CDEF-GHJK")
        compose.onNodeWithText("Stop sharing this code").performScrollTo().performClick()
        compose.onNodeWithText(CONNECTION_COPY.getValue("stopEffect")).assertIsDisplayed()
        Assert.assertFalse(api.requests.contains("DELETE $path"))
    }

    @Test fun typingUsesTheCanonicalParserAndNeverSendsAUuid() {
        api.on("units/$FAMILY_ID/connection-code", """{"exists":false}""")
        val repo = api.repository()
        compose.renderScreen { ConnectionsScreen(repo, testSession()) }
        compose.onNodeWithText("Connect with a relative").performScrollTo().performClick()
        compose.onNodeWithText("Their connection code").performScrollTo().performTextInput("dc1 oI23 4567 89ab cdef ghjk")
        compose.onNodeWithText("Send request").performScrollTo().performClick()
        compose.waitUntil(5_000) { api.requestBodies.any { it.first == "POST" && it.second == path } }
        val body = com.google.gson.JsonParser.parseString(api.requestBodies.last { it.second == path }.third).asJsonObject
        Assert.assertEquals("DC1-0123-4567-89AB-CDEF-GHJK", body["connection_code"].asString)
        Assert.assertFalse(body.has("target_family_id"))
    }

    @Test fun lateMintAfterLockCannotRestoreRawAuthority() {
        val codePath = "units/$FAMILY_ID/connection-code"
        api.onMethod(codePath, "GET", """{"exists":false}""")
            .onMethod(codePath, "POST", """{"code":"DC1-0123-4567-89AB-CDEF-GHJK","expires_at":"2099-11-17T12:00:00Z"}""", 201, bodyDelayMs = 500)
        val repo = api.repository()
        kotlinx.coroutines.runBlocking { repo.tokens.save(com.dossiermd.data.TokenPair("access", "refresh")) }
        compose.renderScreen { ConnectionsScreen(repo, testSession()) }
        compose.onNodeWithText("Connect with a relative").performScrollTo().performClick()
        compose.awaitText("Create code")
        compose.waitUntil(5_000) { runCatching { compose.onNodeWithText("Create code").assertIsEnabled(); true }.getOrDefault(false) }
        compose.onNodeWithText("Create code").performScrollTo().performClick()
        compose.waitUntil(5_000) { api.requests.contains("POST $codePath") }
        compose.runOnIdle { repo.tokens.clearMemory() }
        val afterDelayedBody = System.currentTimeMillis() + 750
        compose.waitUntil(2_000) { System.currentTimeMillis() >= afterDelayedBody }
        compose.waitForIdle()
        Assert.assertEquals(0, compose.countOf("DC1-0123-4567-89AB-CDEF-GHJK"))
        Assert.assertEquals(0, compose.countOf("Copy code"))
    }

    @Test fun cameraDenialKeepsTheSameConnectionCodeParser() {
        api.on("units/$FAMILY_ID/connection-code", """{"exists":false}""")
        val repo = api.repository()
        compose.renderScreen { ConnectionsScreen(repo, testSession()) }
        compose.onNodeWithText("Connect with a relative").performScrollTo().performClick()
        compose.onNodeWithText("Scan QR").performScrollTo().performClick()
        compose.onNodeWithText("Scan connection code").assertIsDisplayed()
        compose.onNodeWithText("Enable camera").assertIsDisplayed()
        // The denied-camera text form must settle at the canonical dialog width.
        compose.onNode(isDialog()).assertWidthIsEqualTo(376.dp)
        compose.onNodeWithText("Connection code").performTextInput("dc1 oI23 4567 89ab cdef ghjk")
        compose.onNodeWithText("Use code").performClick()
        compose.waitUntil(5_000) { api.requestBodies.any { it.first == "POST" && it.second == path } }
        val body = com.google.gson.JsonParser.parseString(api.requestBodies.last { it.second == path }.third).asJsonObject
        Assert.assertEquals("DC1-0123-4567-89AB-CDEF-GHJK", body["connection_code"].asString)
    }

    @Test fun aStalledRequestShowsAnUnconfirmedOutcome() {
        api.on("units/$FAMILY_ID/connection-code", """{"exists":false}""")
            .onMethod(path, "POST", """{"id":"c3","status":"pending","direction":"outgoing","other_family_id":"other","other_family_name":"Relative"}""", 201, bodyDelayMs = 30_000)
        val repo = api.repository()
        compose.renderScreen { ConnectionsScreen(repo, testSession()) }
        compose.onNodeWithText("Connect with a relative").performScrollTo().performClick()
        compose.onNodeWithText("Their connection code").performScrollTo().performTextInput("DC1-0123-4567-89AB-CDEF-GHJK")
        compose.onNodeWithText("Send request").performScrollTo().performClick()
        compose.waitUntil(25_000) { compose.countOf(UNCONFIRMED_WRITE_MESSAGE) > 0 }
        Assert.assertEquals(1, api.requests.count { it == "POST $path" })
    }

    @Test fun discoveryWritesAreDisabledOfflineAndNeverQueued() {
        val repo = api.repository()
        compose.renderScreen { ConnectionsScreen(repo, testSession()) }
        compose.onNodeWithText("Connect with a relative").performScrollTo().performClick()
        compose.awaitText("Create code")
        compose.runOnIdle { OfflineState.markOffline(null) }
        compose.onNodeWithText("Create code").performScrollTo().assertIsNotEnabled()
        compose.onNodeWithText("Scan QR").performScrollTo().assertIsNotEnabled()
        compose.onNodeWithText("Their connection code").performScrollTo().performTextInput("DC1-0123-4567-89AB-CDEF-GHJK")
        compose.onNodeWithText("Send request").performScrollTo().assertIsNotEnabled()
        Assert.assertFalse(api.requests.any { it.startsWith("POST units/") })
    }

    @Test fun hidingToolsRetiresAPendingMintAndReopeningReadsOnlyMetadata() {
        val codePath = "units/$FAMILY_ID/connection-code"
        api.onMethod(codePath, "POST", """{"code":"DC1-0123-4567-89AB-CDEF-GHJK","expires_at":"2099-11-17T12:00:00Z"}""", 201, bodyDelayMs = 500)
        val repo = api.repository()
        compose.renderScreen { ConnectionsScreen(repo, testSession()) }
        compose.onNodeWithText("Connect with a relative").performScrollTo().performClick()
        compose.waitUntil(5_000) { runCatching { compose.onNodeWithText("Create code").assertIsEnabled(); true }.getOrDefault(false) }
        compose.onNodeWithText("Create code").performScrollTo().performClick()
        compose.waitUntil(5_000) { api.requests.contains("POST $codePath") }
        compose.onNodeWithText("Hide connection tools").performScrollTo().performClick()
        val afterDelayedBody = System.currentTimeMillis() + 750
        compose.waitUntil(2_000) { System.currentTimeMillis() >= afterDelayedBody }
        compose.onNodeWithText("Connect with a relative").performScrollTo().performClick()
        compose.waitForIdle()
        Assert.assertEquals(0, compose.countOf("DC1-0123-4567-89AB-CDEF-GHJK"))
        Assert.assertEquals(0, compose.countOf("Copy code"))
        Assert.assertEquals(1, api.requests.count { it == "POST $codePath" })
    }

    private val codePath = "units/$FAMILY_ID/connection-code"
    private val code = "DC1-0123-4567-89AB-CDEF-GHJK"
    private fun openToolsAndCreate(expiry: String = "2099-11-17T12:00:00Z") {
        api.onMethod(codePath, "POST", """{"code":"$code","expires_at":"$expiry"}""", 201)
        // Let the screen's 20-second deadline win; disable transport retries for lost replies.
        val client = okhttp3.OkHttpClient.Builder().readTimeout(60, java.util.concurrent.TimeUnit.SECONDS)
            .retryOnConnectionFailure(false).build()
        val repo = api.repository(client = client)
        compose.renderScreen { ConnectionsScreen(repo, testSession()) }
        compose.onNodeWithText("Connect with a relative").performScrollTo().performClick()
        compose.waitUntil(5_000) { runCatching { compose.onNodeWithText("Create code").assertIsEnabled(); true }.getOrDefault(false) }
        compose.onNodeWithText("Create code").performScrollTo().performClick()
        compose.awaitText(code)
        compose.waitUntil(5_000) { api.requests.count { it == "GET $codePath" } >= 2 }
        // The screen reads the code's status on first composition, again on the lifecycle's ON_START and
        // after the create, and how those interleave varies: a test that counts reads must start from the
        // settled count, not from "at least two".
        var last = -1
        var stable = 0
        val end = System.nanoTime() + 10_000_000_000L
        while (stable < 3 && System.nanoTime() < end) {
            compose.waitForIdle()
            val now = api.requests.count { it == "GET $codePath" }
            if (now == last) stable++ else { stable = 0; last = now }
            Thread.sleep(100)
        }
    }
    private fun confirmCodeAction(label: String) {
        compose.onNodeWithText(label).performScrollTo().performClick()
        compose.onAllNodesWithText(label).onLast().performClick()
    }

    @Test fun proxy503AfterReplaceDropsAuthorityAndBlocksActionsUntilMetadataAnswers() {
        openToolsAndCreate()
        api.onMethodResponse(codePath, "POST") {
            okhttp3.mockwebserver.MockResponse().setResponseCode(503).setHeader("Content-Type", "text/html").setBody("<h1>Unavailable</h1>")
        }
        api.onMethod(codePath, "GET", """{"exists":true}""", 200, bodyDelayMs = 800)
        val reads = api.requests.count { it == "GET $codePath" }
        confirmCodeAction("Replace code")
        compose.awaitText(UNCONFIRMED_WRITE_MESSAGE)
        Assert.assertEquals(0, compose.countOf(code))
        compose.onNodeWithText("Replace code").performScrollTo().assertIsNotEnabled()
        compose.onNodeWithText("Stop sharing this code").performScrollTo().assertIsNotEnabled()
        compose.waitUntil(5_000) { api.requests.count { it == "GET $codePath" } > reads }
        compose.waitUntil(5_000) { runCatching { compose.onNodeWithText("Replace code").assertIsEnabled(); true }.getOrDefault(false) }
        Assert.assertEquals(2, api.requests.count { it == "POST $codePath" })
    }

    @Test fun untypedJson503IsAlsoAnUnknownMintOutcome() {
        openToolsAndCreate()
        api.onMethod(codePath, "POST", """{"detail":{"code":"upstream_failed","message":"Unavailable"}}""", 503)
        confirmCodeAction("Replace code")
        compose.awaitText(UNCONFIRMED_WRITE_MESSAGE)
        Assert.assertEquals(0, compose.countOf(code))
        Assert.assertEquals(2, api.requests.count { it == "POST $codePath" })
    }

    @Test fun anAdmissionShapedBodyFromANonJsonProxyIsStillUnknown() {
        openToolsAndCreate()
        api.onMethodResponse(codePath, "POST") {
            okhttp3.mockwebserver.MockResponse().setResponseCode(503).setHeader("Content-Type", "text/html")
                .setBody("""{"detail":{"code":"security_store_unavailable","message":"Unavailable"}}""")
        }
        confirmCodeAction("Replace code")
        compose.awaitText(UNCONFIRMED_WRITE_MESSAGE)
        Assert.assertEquals(0, compose.countOf(code))
        Assert.assertEquals(2, api.requests.count { it == "POST $codePath" })
    }

    @Test fun typedJsonAdmissionRefusalKeepsDisplayedAuthority() {
        openToolsAndCreate()
        val reads = api.requests.count { it == "GET $codePath" }
        api.onMethod(codePath, "POST", """{"detail":{"code":"security_store_unavailable","message":"Wait before trying again."}}""", 503)
        confirmCodeAction("Replace code")
        // A security-store 503 reads as the shared five-second sign-in copy (tests/fixtures/auth_messages_v1.json).
        compose.awaitText("Sign-in checks are temporarily unavailable. Try again in 5 seconds.")
        Assert.assertEquals(1, compose.countOf(code))
        Assert.assertEquals(reads, api.requests.count { it == "GET $codePath" })
    }

    @Test fun lostStopResponseReconcilesCommittedDeletion() {
        openToolsAndCreate()
        val reads = api.requests.count { it == "GET $codePath" }
        api.onMethodResponse(codePath, "DELETE") {
            api.onMethod(codePath, "GET", """{"exists":false}""", 200)
            okhttp3.mockwebserver.MockResponse().setSocketPolicy(okhttp3.mockwebserver.SocketPolicy.DISCONNECT_AFTER_REQUEST)
        }
        confirmCodeAction("Stop sharing this code")
        compose.awaitText(UNCONFIRMED_WRITE_MESSAGE)
        Assert.assertEquals(0, compose.countOf(code))
        compose.waitUntil(5_000) { api.requests.count { it == "GET $codePath" } > reads }
        compose.waitUntil(5_000) { runCatching { compose.onNodeWithText("Create code").assertIsEnabled(); true }.getOrDefault(false) }
        Assert.assertEquals(1, api.requests.count { it == "DELETE $codePath" })
    }

    @Test fun stopDeadlineUsesSharedCopyAndReconcilesMetadata() {
        openToolsAndCreate()
        val reads = api.requests.count { it == "GET $codePath" }
        api.onMethodResponse(codePath, "DELETE") {
            api.onMethod(codePath, "GET", """{"exists":false}""", 200)
            okhttp3.mockwebserver.MockResponse().setSocketPolicy(okhttp3.mockwebserver.SocketPolicy.NO_RESPONSE)
        }
        confirmCodeAction("Stop sharing this code")
        compose.waitUntil(25_000) { compose.countOf(UNCONFIRMED_WRITE_MESSAGE) > 0 }
        Assert.assertEquals(0, compose.countOf(code))
        compose.waitUntil(5_000) { api.requests.count { it == "GET $codePath" } > reads }
        compose.waitUntil(5_000) { runCatching { compose.onNodeWithText("Create code").assertIsEnabled(); true }.getOrDefault(false) }
        Assert.assertEquals(1, api.requests.count { it == "DELETE $codePath" })
    }

    @Test fun expiryDuringReplaceStillPublishesTheNewResponseAndReleasesBusy() { expiryDuringCodeAction(stop = false) }
    @Test fun expiryDuringStopStillReconcilesAndReleasesBusy() { expiryDuringCodeAction(stop = true) }

    private fun expiryDuringCodeAction(stop: Boolean) {
        openToolsAndCreate(java.time.Instant.now().plusSeconds(5).toString())
        val release = java.util.concurrent.CountDownLatch(1)
        val nextCode = "DC1-1111-2222-3333-4444-5555"
        api.onMethodResponse(codePath, if (stop) "DELETE" else "POST") {
            release.await(10, java.util.concurrent.TimeUnit.SECONDS)
            api.onMethod(codePath, "GET", """{"exists":${!stop}}""", 200)
            okhttp3.mockwebserver.MockResponse().setResponseCode(if (stop) 204 else 201)
                .setHeader("Content-Type", "application/json")
                .setBody(if (stop) "" else """{"code":"$nextCode","expires_at":"2099-11-17T12:00:00Z"}""")
        }
        try {
            confirmCodeAction(if (stop) "Stop sharing this code" else "Replace code")
            compose.waitUntil(7_000) { compose.countOf(code) == 0 }
            release.countDown()
            if (!stop) compose.awaitText(nextCode)
            compose.waitUntil(5_000) { runCatching { compose.onNodeWithText(if (stop) "Create code" else "Replace code").assertIsEnabled(); true }.getOrDefault(false) }
        } finally { release.countDown() }
    }

    // Same literals: web disconnect.test.ts ↔ iOS ConnectionScopeTests.swift.
    @Test fun theCopyForAKeptFamilyMatchesTheOtherClients() {
        Assert.assertNull(linksNotKeptMessage(0))
        Assert.assertEquals("1 family link couldn't be kept. Check how the people in your tree are related.", linksNotKeptMessage(1))
        Assert.assertEquals("3 family links couldn't be kept. Check how the people in your tree are related.", linksNotKeptMessage(3))
        Assert.assertEquals(
            "A name we can't read becomes \"Relative from Smith family\" until you change it.",
            keptNamesNote("Smith family"),
        )
    }

    @Test fun keepingPeopleSaysWhichFamilyLinksWereLost() {
        api.on(path, """[{"id":"c3","status":"accepted","direction":"outgoing","other_family_id":"fam-4","other_family_name":"Smith family"}]""")
        api.on("connections/c3/revoke", """{"id":"c3","status":"revoked","relationships_not_kept":1}""")
        val repo = api.repository()
        compose.renderScreen { ConnectionsScreen(repo, testSession()) }
        compose.awaitText("Disconnect")
        val access = compose.onNodeWithText("People and access").fetchSemanticsNode().boundsInRoot
        val disconnect = compose.onNodeWithText("Disconnect").fetchSemanticsNode().boundsInRoot
        Assert.assertTrue("the destructive action comes last", access.bottom <= disconnect.top)
        compose.onNodeWithText("Disconnect").performClick()
        compose.onNodeWithText("Keep & disconnect").performClick()
        compose.awaitText(linksNotKeptMessage(1)!!)
    }
}
