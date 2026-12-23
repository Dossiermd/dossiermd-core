package com.dossiermd.ui

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import com.dossiermd.data.ErasureRequestOut
import java.io.IOException
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class ErasureStatusCardTest {
    @get:Rule val compose = createComposeRule()

    private fun status(id: String, value: String) = ErasureRequestOut(
        id = id,
        scope = "family",
        status = value,
        accepted_at = "2026-10-04T00:00:00Z",
    )

    @Test fun pollsEveryThreeSecondsAndStopsOnlyOnCompleted() {
        val statuses = listOf("accepted", "stuck", "completed")
        val loaded = mutableListOf<String>()
        val load: suspend (String) -> ErasureRequestOut = { id ->
            loaded.add(id)
            status(id, statuses[loaded.lastIndex])
        }
        compose.renderScreen { ErasureStatusCard("erase-1", load) }
        compose.awaitText("Deleting…")
        compose.runOnIdle { assertEquals(listOf("erase-1"), loaded) }
        compose.advanceVirtualTime(3000)
        compose.onNodeWithText("Deleting…").assertExists()
        compose.runOnIdle { assertEquals(2, loaded.size) }
        compose.advanceVirtualTime(3000)
        compose.awaitText("Deleted")
        compose.advanceVirtualTime(9000)
        compose.runOnIdle { assertEquals(3, loaded.size) }
    }

    @Test fun anUnreachableStatusRetriesWithoutClaimingDeletionCompleted() {
        var calls = 0
        compose.renderScreen {
            ErasureStatusCard("erase-1") { id ->
                calls++
                if (calls == 1) throw IOException("unreachable")
                status(id, "completed")
            }
        }
        compose.awaitText("Deleting…")
        compose.runOnIdle { assertEquals(1, calls) }
        compose.advanceVirtualTime(3000)
        compose.awaitText("Deleted")
        compose.runOnIdle { assertEquals(2, calls) }
    }

    @Test fun statusDialogTitlesAndActionsFollowCompletion() {
        var calls = 0
        compose.renderScreen {
            ErasureStatusDialog("erase-1", "This family is being deleted", "This family has been deleted",
                load = { id -> calls++; status(id, if (calls == 1) "accepted" else "completed") },
                onDismiss = {})
        }
        compose.awaitText("This family is being deleted")
        compose.onNodeWithText("Close").assertExists()
        compose.advanceVirtualTime(3000)
        compose.awaitText("This family has been deleted")
        compose.onNodeWithText("Done").assertExists()
    }

    @Test fun leavingTheCardCancelsPolling() {
        var open by mutableStateOf(true)
        var calls = 0
        compose.renderScreen {
            if (open) ErasureStatusCard("erase-1") { id ->
                calls++
                status(id, "accepted")
            }
        }
        compose.awaitText("Deleting…")
        compose.runOnIdle { assertEquals(1, calls); open = false }
        compose.waitForIdle()
        compose.advanceVirtualTime(9000)
        compose.runOnIdle { assertEquals(1, calls) }
    }
}
