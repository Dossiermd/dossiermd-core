package com.dossiermd.operator

import android.Manifest
import android.app.Application
import android.content.Context
import android.content.pm.PackageManager
import android.view.WindowManager
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performTextInput
import androidx.test.core.app.ApplicationProvider
import com.dossiermd.ui.performClick
import com.dossiermd.ui.performScrollTo
import com.dossiermd.ui.theme.DossierMDTheme
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.shadows.ShadowLooper

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], application = Application::class, qualifiers = "w411dp-h891dp")
class OperatorAppTest {
    @get:Rule val compose = createComposeRule()
    private val context = ApplicationProvider.getApplicationContext<Context>()
    private val console = FakeConsole()
    private val keys = FakeKeys()
    private val store = PairedConsoleStore(context.getSharedPreferences("paired_console", Context.MODE_PRIVATE))
    private val finger = FingerprintPrompt { signature, _, _ -> signature }

    @After fun close() = console.close()

    private fun show(): OperatorModel {
        val model = OperatorModel(store, keys)
        compose.setContent { DossierMDTheme { OperatorApp(model, finger) } }
        return model
    }

    private fun showPaired(): OperatorModel {
        val paired = PairedConsole(console.origin, "ops@example.com", "id")
        store.write(paired)
        keys.create(paired.keyAlias)
        return show()
    }

    private fun awaitText(text: String) = compose.waitUntil(10_000) {
        ShadowLooper.idleMainLooper()
        compose.onAllNodesWithText(text).fetchSemanticsNodes().isNotEmpty()
    }

    @Test fun theFingerprintOpensTheDashboardAndALockTakesItAway() {
        showPaired()
        compose.onNodeWithText("Unlock with fingerprint").performClick()
        awaitText("7 / 9")
        compose.onNodeWithText("2.0 KB").performScrollTo().assertIsDisplayed()
        awaitText("A phone was paired with your account")
        // An open dialog goes with the page.
        compose.onNodeWithContentDescription("Menu").performClick()
        compose.onNodeWithText("Unpair this phone").performScrollTo().performClick()
        awaitText("Unpair this phone?")
        compose.onNodeWithText("Cancel").performClick()
        compose.onNodeWithContentDescription("Lock now").performClick()
        awaitText("Console locked")
        compose.onNodeWithText("7 / 9").assertDoesNotExist()
    }

    @Test fun theLockScreenAsksForThePasswordWhenItIsDue() {
        console.passwordRequired = true
        showPaired()
        compose.onNodeWithText("Unlock with fingerprint").performClick()
        awaitText("Password")
        compose.onNodeWithText("Unlock with fingerprint").assertIsNotEnabled()
        compose.onNodeWithText("Password").performTextInput(FakeConsole.PASSWORD)
        compose.onNodeWithText("Unlock with fingerprint").performClick()
        awaitText("7 / 9")
    }

    @Test fun pairingNamesTheHostThatGetsThePassword() {
        show()
        compose.onNodeWithText("Pair and unlock").performScrollTo().assertIsNotEnabled()
        compose.onNodeWithText("Console address").performScrollTo()
        compose.onNodeWithText("Console address").performTextInput("admin.example.com")
        compose.onNodeWithText("Your password goes to admin.example.com. Only continue if this is your own console.")
            .performScrollTo().assertIsDisplayed()
    }

    @Test fun aLockEmptiesATypedPassword() {
        console.passwordRequired = true
        val model = showPaired()
        compose.onNodeWithText("Unlock with fingerprint").performClick()
        awaitText("Password")
        compose.onNodeWithText("Password").performTextInput(FakeConsole.PASSWORD)
        compose.runOnIdle { model.lock() }
        compose.onNodeWithText("Unlock with fingerprint").performClick()
        awaitText("Password")
        compose.onNodeWithText("Unlock with fingerprint").assertIsNotEnabled()
    }

    @Test fun nothingOnTheScreenCanBeCaptured() {
        val activity = Robolectric.buildActivity(MainActivity::class.java).setup()
        assertTrue(activity.get().window.attributes.flags and WindowManager.LayoutParams.FLAG_SECURE != 0)
        activity.destroy()
    }

    @Test fun theAppAsksForNothingItDoesNotUse() {
        val asked = context.packageManager.getPackageInfo(context.packageName, PackageManager.GET_PERMISSIONS)
            .requestedPermissions!!.toSet().filterNot { it.startsWith(context.packageName) }.toSet()
        assertEquals(
            setOf(
                Manifest.permission.INTERNET,
                Manifest.permission.CAMERA,
                Manifest.permission.USE_BIOMETRIC,
                // From the biometric library, for Android 8, and from ML Kit's scanner.
                "android.permission.USE_FINGERPRINT",
                Manifest.permission.ACCESS_NETWORK_STATE,
            ),
            asked,
        )
        assertEquals(0, context.applicationInfo.flags and android.content.pm.ApplicationInfo.FLAG_ALLOW_BACKUP)
    }
}
