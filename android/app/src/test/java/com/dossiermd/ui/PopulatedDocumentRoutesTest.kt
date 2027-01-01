package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.theme.ThemeMode
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** Synthetic populated entities through the real NavHost; the live missing-ID crawl cannot prove these links. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class PopulatedDocumentRoutesTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val document = """{"id":"doc-populated","member_id":"mem-1","filename":"Discharge summary.pdf","content_type":"application/pdf","scan_status":"clean","document_type":"discharge_summary","document_date":"2026-09-01","size_bytes":245760,"linked_record_ids":["condition-1"],"tags":[],"exclude_from_processing":false}"""
    @Before fun setup() {
        ActivePerson.memberId = "mem-1"; PendingAdd.target = null; PendingNav.route = null
        api = FakeApi()
            .on("$base/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true}]""")
            .on("$base/notifications", "[]").on("$base/usage", "{}")
            .on("$base/documents", "[$document]")
            .on("$base/documents/doc-populated", document)
            .on("$base/documents/doc-populated/share-links", "[]")
            .on("$base/records", """[{"id":"condition-1","member_id":"mem-1","record_type":"condition","title":"Asthma","date":"2026-09-01","data":{}}]""")
            // A linked record opens the record detail: the record itself and the documents linked to it.
            .on("$base/records/condition-1", """{"id":"condition-1","member_id":"mem-1","record_type":"condition","title":"Asthma","occurred_on":"2026-09-01"}""")
            .on("$base/records/condition-1/document-links", """{"documents":[$document],"collections":[]}""")
            .on("$base/members/mem-1/hubs", """[{"id":"asthma-hub","member_id":"mem-1","record_id":"condition-1","title":"Asthma tracking","tile_count":1}]""")
            .on("$base/hubs/asthma-hub", """{"id":"asthma-hub","member_id":"mem-1","record_id":"condition-1","title":"Asthma tracking","version":1,"default_window":{"preset":"90d"},"tiles":[{"id":"meds","kind":"medications"}]}""")
            .on("$base/members/mem-1", """{"id":"mem-1","display_name":"Robert Ellison","is_self":true}""")
            .on("$base/members/mem-1/hub-data", """{"window":{"start":"2026-08-01T00:00:00Z","end":"2026-09-28T23:59:59Z","preset":"90d"},"tz":"UTC","generated_at":"2026-09-28T12:00:00Z","tiles":[]}""")
            .on("$base/supplements", "[]")
            .on("$base/lab-catalog", "{}")
            .on("$base/documents/doc-populated/extract", """{"member_id":"mem-1","text_preview":"Weight 71 kg","candidates":[{"metric_type":"weight","value":71,"unit":"kg","label":"Weight","context":"Weight 71 kg","source":"regex","confidence":0.7,"measured_at":"2026-09-01T08:30:00"}]}""")
    }
    @After fun teardown() {
        api.stop(); ActivePerson.memberId = null; PendingAdd.target = null; PendingNav.route = null
    }
    private fun render(theme: ThemeMode = ThemeMode.LIGHT, scale: Float = 1f) {
        val vm = testViewModel(api.repository())
        compose.renderScreen(theme = theme, fontScale = scale) {
            MainShell(vm, AuthState.LoggedIn(testSession()), foregroundServices = false,
                initialDestination = "document/doc-populated")
        }
    }
    private fun awaitPopulated() {
        compose.awaitText("Asthma")
        compose.onNodeWithText("Load PDF preview").assertExists()
        compose.onNodeWithText("Discharge summary", substring = false).assertIsDisplayed()
        compose.onNodeWithText("Discharge summary.pdf").assertDoesNotExist()
        compose.onNodeWithContentDescription("Summary").assertIsDisplayed()
        compose.awaitText("Robert")
        compose.onNodeWithText("Robert Ellison", substring = false).assertDoesNotExist()
        compose.onNodeWithText("2026-09-01", substring = true).assertDoesNotExist()
        // The shell makes a document detail a standalone
        // screen: `showShellNavigation` hides the whole bottom bar here (its own Back affordance
        // replaces it), so no "More" tab node exists to select — matching this file's own later
        // assertions (extract/share routes) that already read it this way.
        compose.onNode((hasText("More") or hasContentDescription("More")) and isSelectable()).assertDoesNotExist()
    }
    @Test fun populatedDetailOpensItsReviewAndReturnsWithoutDownloadingOrImporting() {
        render(); awaitPopulated()
        compose.capture("actual-shell-document-populated")
        // The row is one merged clickable node carrying its label ("Asthma · Robert Ellison": the record's title
        // and its owner, as the linked-record labels read on every surface) and its type ("Condition").
        val linkedRow = hasClickAction() and hasText("Asthma · Robert Ellison", substring = false)
        // The detail is one scrolling column (DocumentDetailScaffold), not a lazy list: scroll the row into view.
        compose.onNode(linkedRow).performScrollTo().assertExists().performClick()
        // The linked record opens its own detail: its kind, the person and the documents linked back to it.
        compose.awaitText("Linked documents")
        compose.awaitText("Condition")
        compose.onNodeWithText("Robert Ellison").assertExists()
        // The linked document is listed by its display name (no custom name, so the filename).
        compose.awaitText("Discharge summary.pdf")
        compose.onNodeWithContentDescription("Back").performClick()
        compose.awaitText("Load PDF preview")
        compose.onNodeWithText("Review extracted readings").performScrollTo().performClick()
        compose.awaitText("Likely")
        compose.onNodeWithText("What we read off it").assertIsDisplayed()
        compose.onNode((hasText("More") or hasContentDescription("More")) and isSelectable()).assertDoesNotExist()
        compose.capture("actual-shell-document-review-populated")
        Assert.assertTrue(api.requests.contains("POST $base/documents/doc-populated/extract"))
        Assert.assertTrue(api.requests.none { it == "POST $base/measurements" || it.endsWith("/content") })
        compose.onNodeWithContentDescription("Back").performClick()
        compose.awaitText("Asthma")
        compose.onNodeWithText("Discharge summary", substring = false).assertIsDisplayed()
    }
    @Test fun darkDetailShareOpensScopedFormAndBackReturnsToDocument() {
        render(ThemeMode.DARK); awaitPopulated()
        compose.capture("actual-shell-document-populated-dark")
        compose.onNodeWithText("Share", substring = false).assertIsDisplayed().performClick()
        compose.awaitText("Create link")
        compose.onNodeWithText("Share this document").assertIsDisplayed()
        // The sharing view appends the owner to this
        // subtitle ("Discharge summary.pdf · Robert Ellison"), so an exact match no longer finds
        // it — substring instead.
        compose.onNodeWithText("Discharge summary.pdf", substring = true).assertExists()
        compose.onNodeWithText("Send to").assertDoesNotExist()
        compose.onNodeWithText("Link expires").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Password protection").performScrollTo().assertIsDisplayed()
        compose.onNode((hasText("More") or hasContentDescription("More")) and isSelectable()).assertDoesNotExist()
        compose.capture("actual-shell-document-share-populated-dark")
        Assert.assertTrue(api.requests.none { it == "POST $base/documents/doc-populated/share-links/prepare" })
        compose.onNodeWithContentDescription("Back").performClick()
        compose.awaitText("Asthma")
    }
    @Test fun failedDocumentReadIsRetryableAndDoesNotPretendEntityIsMissing() {
        api.on("$base/documents/doc-populated", "{}", 503)
        render(scale = 2f)
        compose.awaitText("Could not load this document. Try again.")
        compose.onNodeWithText("This document couldn't be found.").assertDoesNotExist()
        compose.capture("actual-shell-document-read-failure-large")
        api.on("$base/documents/doc-populated", document)
        compose.onNodeWithText("Try again", substring = false).performScrollTo().performClick()
        awaitPopulated()
        // One read per load (`DossierShell` keeps ONE Scaffold per nav form, so a route that hides the
        // bar is no longer composed twice): the failed first read, plus the real retry. Not "at least
        // two" - a second initial read is the regression this pins.
        Assert.assertEquals(2, api.requests.count { it == "GET $base/documents/doc-populated" })
    }
    @Test fun missingDocumentRemainsAnAccurateNotFoundState() {
        api.on("$base/documents/doc-populated", "{}", 404)
        render()
        compose.awaitText("This document couldn't be found.")
        compose.onNodeWithText("Try again", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Share", substring = false).assertDoesNotExist()
    }
}
