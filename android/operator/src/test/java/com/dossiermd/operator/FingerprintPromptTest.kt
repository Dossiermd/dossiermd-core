package com.dossiermd.operator

import android.app.Application
import androidx.fragment.app.FragmentActivity
import java.security.KeyPairGenerator
import java.security.Signature
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.shadows.ShadowLooper

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], application = Application::class)
class FingerprintPromptTest {
    private val signature = Signature.getInstance("SHA256withECDSA").apply {
        initSign(KeyPairGenerator.getInstance("EC").apply { initialize(256) }.generateKeyPair().private)
    }
    private val controller = Robolectric.buildActivity(FragmentActivity::class.java)
        .also { it.get().setTheme(androidx.appcompat.R.style.Theme_AppCompat) }.setup()
    private val fragments get() = controller.get().supportFragmentManager.fragments.size

    private fun ask() = CoroutineScope(Dispatchers.Main).async {
        controller.get().fingerprintPrompt().release(signature, "Unlock", "console")
    }.also { ShadowLooper.idleMainLooper() }

    @Test fun thePromptWaitsUntilTheAppIsInFrontAgain() {
        controller.pause().stop()
        val answer = ask()
        assertFalse(answer.isCompleted)
        assertEquals(0, fragments)
        controller.restart().start().resume()
        ShadowLooper.idleMainLooper()
        assertTrue(fragments > 0 || answer.isCompleted)
    }

    @Test fun aClosedScreenAnswersLikeACancel() {
        controller.pause().stop()
        val answer = ask()
        controller.destroy()
        ShadowLooper.idleMainLooper()
        assertTrue(answer.isCompleted)
        assertNull(answer.getCompleted())
    }
}
