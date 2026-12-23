package com.dossiermd.operator

import android.content.Context
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onLast
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.test.core.app.ApplicationProvider
import com.dossiermd.ui.performClick
import com.dossiermd.ui.performScrollTo
import com.dossiermd.ui.theme.DossierMDTheme
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.robolectric.shadows.ShadowLooper

/** An unlocked app in front of a [FakeConsole], for the tests of its pages. */
abstract class ConsolePageHarness {
    @get:Rule val compose = createComposeRule()
    private val context = ApplicationProvider.getApplicationContext<Context>()
    protected val console = FakeConsole()
    private val keys = FakeKeys()
    private val store = PairedConsoleStore(context.getSharedPreferences("paired_console", Context.MODE_PRIVATE))
    /** The tests of the public pages run without one, whatever this build has. */
    protected open val extension = OperatorExtension()
    protected var finger = FingerprintPrompt { signature, _, _ -> signature }

    @After fun close() {
        console.close()
        assertEquals(emptyList<String>(), console.broken.toList())
    }

    /** Signs in, with [answers] by method and path. */
    protected fun signIn(answers: Map<String, String>) {
        console.answers += answers
        val paired = PairedConsole(console.origin, "ops@example.com", "id")
        store.write(paired)
        keys.create(paired.keyAlias)
        val model = OperatorModel(store, keys)
        compose.setContent {
            CompositionLocalProvider(LocalExtension provides extension) {
                DossierMDTheme { OperatorApp(model) { signature, title, subtitle -> finger.release(signature, title, subtitle) } }
            }
        }
        compose.onNodeWithText("Unlock with fingerprint").performClick()
        awaitText("7 / 9")
    }

    protected fun awaitText(text: String) = compose.waitUntil(10_000) {
        ShadowLooper.idleMainLooper()
        compose.onAllNodesWithText(text).fetchSemanticsNodes().isNotEmpty()
    }

    protected fun await(condition: () -> Boolean) = compose.waitUntil(10_000) {
        ShadowLooper.idleMainLooper()
        condition()
    }

    protected fun goTo(page: String) {
        compose.onNodeWithContentDescription("Menu").performClick()
        compose.onAllNodesWithText(page).onLast().performClick()
    }

    protected fun tap(text: String) = compose.onNodeWithText(text).performScrollTo().performClick()
}
