package com.dossiermd.ui

import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.SemanticsMatcher
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.hasAnyAncestor
import androidx.compose.ui.test.hasClickAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isDialog
import androidx.compose.ui.test.isEnabled
import androidx.compose.ui.test.isSelectable
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performTextInput
import com.dossiermd.data.ApiService
import com.dossiermd.data.SupplementOut
import com.dossiermd.data.offline.OfflinePolicy
import kotlinx.coroutines.awaitCancellation
import okhttp3.RequestBody
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.LocalDate
import java.util.concurrent.atomic.AtomicInteger

/**
 * The Add supplement page cannot be closed while its save is in flight (the ✕, back and the
 * dismiss request are all gated on busy), and its save ran with no bound. OkHttp's socket timers
 * end neither a DNS black hole nor a trickling link, so a save the network never answered held
 * the page — and every way out of it — for as long as the link stayed up.
 *
 * The create never answers here ([awaitCancellation] — cancellable, so the deadline can end it),
 * and the form deadline runs on the composition's virtual clock ([advanceVirtualTime]).
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class AddSupplementDeadlineTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val creates = AtomicInteger()

    @Before fun setup() {
        OfflineState.markOnline()
        ActivePerson.memberId = "mem-1"
        api = FakeApi()
            .on("$base/members", """[{"id":"mem-1","display_name":"Maya Ellison","is_self":true},{"id":"mem-2","display_name":"Robert Ellison"}]""")
            .on("$base/usage", """{"default_private":false}""")
            .on("$base/supplements", """[{"id":"existing","member_id":"mem-1","kind":"supplement","active":true,"name":"Existing supplement","dose":1,"dose_unit":"tablet","frequency":"daily","target_per_day":1,"started_on":"2026-08-01"}]""")
            .on("$base/supplement-intakes", "[]")
    }
    @After fun cleanup() { api.stop(); ActivePerson.memberId = null; OfflineState.markOnline() }

    private fun dialogField(label: String) =
        hasText(label, substring = false) and
            SemanticsMatcher.keyIsDefined(SemanticsProperties.EditableText) and
            hasAnyAncestor(isDialog())

    @Test fun aSupplementSaveThatNeverAnswersCanBeDismissed() {
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            // The retained attempt dispatches its frozen bytes, so this is the overload that is called.
            override suspend fun addSupplement(familyId: String, body: RequestBody, idempotencyKey: String?): SupplementOut {
                creates.incrementAndGet()
                awaitCancellation()
            }
        })
        val session = testSession(onboarding = mapOf("welcome" to "done", "supplements" to "done"))
        val vm = testViewModel(repo)
        compose.renderScreen(heightDp = 900) {
            SupplementsScreen(vm, session, kind = "supplement", preselectMemberId = "mem-1", day = LocalDate.of(2026, 9, 7))
        }
        compose.awaitText("Existing supplement")
        compose.onNode(hasText("Add supplement", substring = false)).performClick()
        compose.awaitText("Custom")
        compose.onNode(hasText("Custom", substring = false) and hasClickAction() and hasAnyAncestor(isDialog())).performClick()
        compose.onNode(dialogField("Name")).performTextInput("Creatine")
        compose.onNode(dialogField("Dose")).performTextInput("5")
        compose.onNode(hasText("g", substring = false) and isSelectable() and hasAnyAncestor(isDialog())).performScrollTo().performClick()
        val save = hasText("Add supplement", substring = false) and hasClickAction() and isEnabled() and hasAnyAncestor(isDialog())
        compose.waitUntil(10_000) { compose.onAllNodes(save).fetchSemanticsNodes().isNotEmpty() }
        compose.onNode(save).performClick()
        compose.waitUntil(10_000) { creates.get() == 1 }

        // Short of the deadline the save is still in flight, and the page cannot be left.
        compose.advanceVirtualTime(OfflinePolicy.FORM_WRITE_DEADLINE_MS - 2_000)
        assertTrue("the save is still in flight", compose.countOf("Saving…") > 0)
        compose.onNodeWithContentDescription("Close").assertIsNotEnabled()

        compose.advanceVirtualTime(4_000)
        // A keyed create: the outcome is unknown, so the form freezes on the sent bytes and offers Retry.
        compose.waitUntil(10_000) { compose.countOf(KEYED_WRITE_UNKNOWN) > 0 }
        assertFalse("a deadline is not proof of being offline", compose.countOf(OFFLINE_WRITE_MESSAGE) > 0)
        assertEquals("Saving… is gone", 0, compose.countOf("Saving…"))
        compose.onNodeWithContentDescription("Close").assertIsEnabled()
        compose.onNode(dialogField("Name")).assertExists()
        assertEquals(1, creates.get())
    }
}
