package com.dossiermd.ui

import androidx.compose.foundation.layout.Column
import androidx.compose.material3.Text
import androidx.compose.material3.TextField
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleOwner
import androidx.lifecycle.LifecycleRegistry
import androidx.lifecycle.compose.LocalLifecycleOwner
import org.junit.After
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
class RecoveryVisibleReadTest {
    @get:Rule val compose = createComposeRule()
    @After fun cleanup() { OfflineState.markOnline() }

    @Test fun returnOnlineRestartsOnlyTheForegroundLiveStream() {
        OfflineState.markOnline()
        val owner = object : LifecycleOwner {
            val registry = LifecycleRegistry(this)
            override val lifecycle: Lifecycle get() = registry
        }
        var starts = 0
        var stops = 0
        compose.runOnIdle { owner.registry.currentState = Lifecycle.State.STARTED }
        compose.renderScreen {
            CompositionLocalProvider(LocalLifecycleOwner provides owner) {
                RecoveryStreamEffect(onStart = { starts++ }, onStop = { stops++ })
            }
        }
        compose.runOnIdle { assertEquals(1, starts); OfflineState.markOffline(1_234) }
        compose.runOnIdle { assertEquals(1, starts); OfflineState.markOnline() }
        compose.runOnIdle { assertEquals(2, starts); assertEquals(1, stops) }
        compose.runOnIdle { owner.registry.currentState = Lifecycle.State.CREATED }
        compose.runOnIdle { OfflineState.markOffline(1_234); OfflineState.markOnline() }
        compose.runOnIdle { assertEquals(2, starts) }
        compose.runOnIdle { owner.registry.currentState = Lifecycle.State.STARTED }
        compose.runOnIdle { assertEquals(3, starts) }
    }

    @Test fun healthSyncsOnReturnAndOnceTheOwnPersonIsKnown() {
        val owner = object : LifecycleOwner {
            val registry = LifecycleRegistry(this)
            override val lifecycle: Lifecycle get() = registry
        }
        val synced = mutableListOf<String?>()
        var session by mutableStateOf(testSession().copy(selfMemberId = null, selfLocked = true))
        compose.runOnIdle { owner.registry.currentState = Lifecycle.State.STARTED }
        compose.renderScreen {
            CompositionLocalProvider(LocalLifecycleOwner provides owner) {
                AutoSyncHealthEffect(session) { synced += it.selfMemberId }
            }
        }
        compose.runOnIdle { assertEquals(emptyList<String?>(), synced); session = session.copy(selfMemberId = "mem-1", selfLocked = false) }
        compose.runOnIdle { assertEquals(listOf<String?>("mem-1"), synced) }
        compose.runOnIdle { owner.registry.currentState = Lifecycle.State.CREATED; session = session.copy(selfMemberId = "mem-2") }
        compose.runOnIdle { owner.registry.currentState = Lifecycle.State.STARTED }
        compose.runOnIdle { assertEquals(listOf<String?>("mem-1", "mem-2"), synced) }
    }

    @Test fun returnOnlineRefreshesMountedReadWithoutRemountingItsDraft() {
        OfflineState.markOffline(1_234)
        var reads = 0
        compose.renderScreen {
            val data by load("same-person") {
                reads++
                if (OfflineState.offline) "Saved reading" else "Live reading"
            }
            data?.getOrNull()?.let { reading ->
                // Draft belongs to the mounted editor, not the resource refresh key.
                var draft by remember { mutableStateOf("") }
                Column {
                    Text(reading)
                    TextField(draft, { draft = it }, Modifier.testTag("draft"))
                }
            }
        }
        compose.onNodeWithText("Saved reading").assertExists()
        compose.onNodeWithTag("draft").performTextInput("unsaved note")
        compose.runOnIdle { OfflineState.markOnline() }
        compose.onNodeWithText("Live reading").assertExists()
        compose.onNodeWithTag("draft").assertTextEquals("unsaved note")
        compose.runOnIdle { OfflineState.markOnline() }
        compose.runOnIdle { assertEquals(2, reads) }
    }
}
