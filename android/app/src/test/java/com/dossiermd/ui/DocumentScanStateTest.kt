package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.DocumentOut
import com.dossiermd.data.PendingUploads
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import org.robolectric.shadows.ShadowLooper
import org.robolectric.shadows.ShadowToast

/**
 * The background malware scan on the Android document row and avatar:
 * a pending file is tagged and asks the server for nothing, a removed one says so, a settled
 * one shows no tag, and a pending avatar never fetches.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class DocumentScanStateTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi

    @Before fun setup() {
        api = FakeApi().strict()
        PendingUploads.clear()
        ShadowToast.reset()
    }

    @After fun teardown() {
        PendingUploads.clear()
        ShadowToast.reset()
        api.stop()
    }

    private fun doc(status: String?) = DocumentOut(
        "d1", "mem-1", filename = "referral.pdf", content_type = "application/pdf",
        document_type = "letter", scan_status = status,
    )

    private fun contentRequests() = api.requests.filter { it.contains("/content") }

    @Test fun pendingRowShowsTheCheckingTagAndOpeningAsksTheServerForNothing() {
        val repo = api.repository()
        compose.renderScreen { DocumentRow(repo, FAMILY_ID, doc("pending")) }
        compose.onNodeWithText(SCAN_PENDING_LABEL).assertExists()

        compose.onNodeWithText("referral.pdf").performClick()
        compose.waitForIdle()

        assertEquals(SCAN_PENDING_HINT, ShadowToast.getTextOfLatestToast())
        assertTrue("a pending file must not be requested", contentRequests().isEmpty())
    }

    @Test fun removedRowShowsTheRemovedTagAndStatesWhy() {
        val repo = api.repository()
        compose.renderScreen { DocumentRow(repo, FAMILY_ID, doc("blocked")) }
        compose.onNodeWithText(SCAN_BLOCKED_LABEL).assertExists()

        compose.onNodeWithText("referral.pdf").performClick()
        compose.waitForIdle()

        assertEquals(SCAN_BLOCKED_HINT, ShadowToast.getTextOfLatestToast())
        assertTrue(contentRequests().isEmpty())
    }

    @Test fun settledRowsShowNoScanTag() {
        val repo = api.repository()
        compose.renderScreen { DocumentRow(repo, FAMILY_ID, doc("clean"), openExternally = {}) }
        compose.onNodeWithText(SCAN_PENDING_LABEL).assertDoesNotExist()
        compose.onNodeWithText(SCAN_BLOCKED_LABEL).assertDoesNotExist()
    }

    @Test fun pendingRowOffersNoShareOrReparseWhileChecking() {
        val repo = api.repository()
        val row = doc("pending").copy(parse_status = "skipped")
        compose.renderScreen { DocumentRow(repo, FAMILY_ID, row) }
        compose.onNodeWithText("referral.pdf").performTouchInput { longClick() }
        // Present but disabled, each stating the reason.
        compose.onNodeWithText("Share with a temporary link").assertExists().assertHasNoClickAction()
        compose.onNodeWithText("Re-parse (extract text / OCR)").assertExists().assertHasNoClickAction()
        compose.onAllNodesWithText(SCAN_PENDING_HINT).assertCountEquals(2)
    }

    @Test fun removedRowHidesShareAndReparse() {
        val repo = api.repository()
        val row = doc("blocked").copy(parse_status = "skipped")
        compose.renderScreen { DocumentRow(repo, FAMILY_ID, row) }
        compose.onNodeWithText("referral.pdf").performTouchInput { longClick() }
        compose.onNodeWithText("Share with a temporary link").assertDoesNotExist()
        compose.onNodeWithText("Re-parse (extract text / OCR)").assertDoesNotExist()
    }

    @Test fun aPendingAvatarWithNoLocalCopyNeverFetchesAndShowsInitials() {
        val repo = api.repository()
        compose.renderScreen {
            MemberAvatar(repo, FAMILY_ID, "scan-avatar-none", "Maya West", hasPhoto = true, photoScanStatus = "pending")
        }
        compose.onNodeWithText("MW").assertExists()
        ShadowLooper.idleMainLooper()
        assertTrue("the server would 409; nothing may be asked", api.requests.none { it.contains("/photo") })
    }

    @Test fun aPendingAvatarWithALocalCopyShowsTheLocalImageWithoutFetching() {
        val bitmap = android.graphics.Bitmap.createBitmap(4, 4, android.graphics.Bitmap.Config.ARGB_8888)
        bitmap.eraseColor(android.graphics.Color.RED)
        val png = java.io.ByteArrayOutputStream()
            .also { bitmap.compress(android.graphics.Bitmap.CompressFormat.PNG, 100, it) }.toByteArray()
        PendingUploads.put("scan-avatar-local", png, "image/png")
        val repo = api.repository()
        compose.renderScreen {
            MemberAvatar(repo, FAMILY_ID, "scan-avatar-local", "Maya West", hasPhoto = true, photoScanStatus = "pending")
        }
        compose.onNodeWithContentDescription("Maya West").assertExists()
        assertTrue(api.requests.none { it.contains("/photo") })
    }

    /** A photo just replaced: status pending + local bytes. Nothing evicts the copy or asks /photo. */
    @Test fun aPendingAvatarKeepsItsLocalCopyAndNeverAsksThePhotoEndpoint() {
        PendingUploads.put("scan-avatar-keep", byteArrayOf(1, 2, 3), "image/png")
        val repo = api.repository()
        compose.renderScreen {
            MemberAvatar(repo, FAMILY_ID, "scan-avatar-keep", "Maya West", hasPhoto = true, photoScanStatus = "pending")
        }
        compose.waitForIdle()
        assertTrue(PendingUploads.get("scan-avatar-keep") != null)
        assertTrue(api.requests.none { it.contains("/photo") })
    }

    @Test fun aSecondPendingReplacementShowsTheNewLocalImage() {
        fun png(color: Int, size: Int): ByteArray {
            val b = android.graphics.Bitmap.createBitmap(size, size, android.graphics.Bitmap.Config.ARGB_8888)
            b.eraseColor(color)
            return java.io.ByteArrayOutputStream().also { b.compress(android.graphics.Bitmap.CompressFormat.PNG, 100, it) }.toByteArray()
        }
        val a = png(android.graphics.Color.RED, 4)
        val b = png(android.graphics.Color.BLUE, 8)
        PendingUploads.put("scan-avatar-twice", a, "image/png")
        val version = androidx.compose.runtime.mutableStateOf(0)
        val repo = api.repository()
        compose.renderScreen {
            version.value // the caller's re-key on a replacement
            androidx.compose.runtime.key(version.value) {
                MemberAvatar(repo, FAMILY_ID, "scan-avatar-twice", "Maya West", hasPhoto = true, photoScanStatus = "pending")
            }
        }
        compose.onNodeWithContentDescription("Maya West").assertExists()
        PendingUploads.put("scan-avatar-twice", b, "image/png")
        compose.runOnIdle { version.value++ }
        compose.waitForIdle()
        compose.onNodeWithContentDescription("Maya West").assertExists()
        assertTrue(PendingUploads.get("scan-avatar-twice")!!.first.contentEquals(b))
        assertTrue(api.requests.none { it.contains("/photo") })
    }

    @Test fun scanPollingFollowsTheCadenceStopsAndResetsWhenNothingIsPending() {
        compose.mainClock.autoAdvance = false
        val pending = androidx.compose.runtime.mutableStateOf(true)
        var polls = 0
        compose.setContent { ScanPolling(pending.value) { polls++ } }
        // 24 polls at 5 s (to 120 s) + 16 at 30 s (to 600 s), then it stops. The idle that
        // setContent runs may already have consumed some virtual time, so allow one poll of slack.
        compose.mainClock.advanceTimeBy(700_000)
        assertTrue("cadence total was $polls", polls in 40..41)
        val settled = polls
        compose.mainClock.advanceTimeBy(300_000); assertEquals("stopped after 10 min", settled, polls)
        // Nothing pending resets the clock: a new pending row starts again at 5 s.
        compose.mainClock.autoAdvance = true
        compose.runOnIdle { pending.value = false }
        compose.waitForIdle()
        compose.mainClock.autoAdvance = false
        compose.mainClock.advanceTimeBy(60_000); assertEquals(settled, polls)
        compose.mainClock.autoAdvance = true
        compose.runOnIdle { pending.value = true }
        compose.waitForIdle()
        compose.mainClock.autoAdvance = false
        val before = polls
        compose.mainClock.advanceTimeBy(5_200)
        assertEquals("restarted at the 5 s cadence", before + 1, polls)
    }

    @Test fun aSettledAvatarEvictsTheLocalCopy() {
        PendingUploads.put("scan-avatar-evict", byteArrayOf(1, 2, 3), "image/png")
        val repo = api.repository()
        compose.renderScreen {
            MemberAvatar(repo, FAMILY_ID, "scan-avatar-evict", "Maya West", hasPhoto = false, photoScanStatus = "clean")
        }
        compose.waitForIdle()
        assertEquals(null, PendingUploads.get("scan-avatar-evict"))
    }
}
