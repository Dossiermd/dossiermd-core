package com.dossiermd

import android.app.Application
import android.content.Intent
import android.content.IntentSender
import android.os.Build
import android.os.Bundle
import androidx.activity.compose.setContent
import androidx.fragment.app.FragmentActivity
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.LaunchedEffect
import androidx.lifecycle.ViewModelProvider.AndroidViewModelFactory.Companion.APPLICATION_KEY
import androidx.lifecycle.viewmodel.compose.viewModel
import androidx.lifecycle.viewmodel.initializer
import androidx.lifecycle.viewmodel.viewModelFactory
import com.dossiermd.data.TokenStore
import com.dossiermd.ui.AppRoot
import com.dossiermd.ui.AuthState
import com.dossiermd.ui.HiddenShell
import com.dossiermd.ui.HubShortcutSync
import com.dossiermd.ui.HubShortcutsRefresh
import com.dossiermd.ui.LocalHubProfileUpdated
import com.dossiermd.ui.MainViewModel
import com.dossiermd.ui.setSecure
import com.dossiermd.ui.DebugRouteEntry
import com.dossiermd.ui.PendingNav
import com.dossiermd.ui.PendingReset
import com.dossiermd.ui.ResetLink
import com.dossiermd.ui.pendingNavDestination
import com.dossiermd.ui.resetLinkFromUrl
import kotlinx.coroutines.runBlocking

/**
 * Single Compose host. Also the (aliased) target for Health Connect's
 * privacy-rationale intents declared in the manifest — landing here is fine; the
 * Health screen explains why we read vitals. The theme (light/dark/system) is applied
 * inside AppRoot so the in-app appearance toggle takes effect immediately.
 *
 * A tapped system notification or hub shortcut may carry [EXTRA_NAV_ROUTE];
 * we hand it to [PendingNav] for the Compose tree to navigate to.
 *
 * Extends [FragmentActivity] (not bare ComponentActivity) because
 * androidx.biometric's BiometricPrompt hosts itself in a fragment and requires a
 * FragmentActivity to show the fingerprint/face dialog (see data/AppLock.kt).
 */
class MainActivity : FragmentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        // The recents thumbnail is the half nobody opts into: it is captured by the system when
        // the app is backgrounded, so a medical record sits in the task switcher for anyone who
        // picks the phone up. Suppressing just the thumbnail costs the user nothing — unlike
        // FLAG_SECURE it does not confiscate their own screenshots — so it is unconditional.
        // API 33+ only; minSdk is 26, so below that the lock-aware FLAG_SECURE default is the
        // entire mitigation.
        // ↔ iOS App/ScenePrivacyCover.swift ScenePrivacyCoverController: unconditional switcher privacy.
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            setRecentsScreenshotEnabled(false)
        }
        applySecureScreen()
        // A saved instance means this intent was handled before.
        if (savedInstanceState == null) {
            takeResetLink(intent)
            takeDoseMember(intent)
        }
        handleIntent(intent)
        setContent {
            // The reset screen takes a password and a recovery phrase: no screenshots while it shows.
            LaunchedEffect(PendingReset.link) { applySecureScreen() }
            // Same activity owner and key as AppRoot: no second session or recovery loop.
            val vm: MainViewModel = viewModel(factory = viewModelFactory {
                initializer { MainViewModel(this[APPLICATION_KEY] as Application) }
            })
            val session = (vm.auth as? AuthState.LoggedIn)?.session
            // No session while the app lock is up (or the locked app is away): the launcher labels
            // stay removed until the unlock, and a rebuild in flight is cancelled with the effect.
            HubShortcutSync(vm.repo, session.takeIf { vm.launcherShortcutsAllowed })
            CompositionLocalProvider(LocalHubProfileUpdated provides { _ ->
                vm.reloadSession()
            }) { AppRoot() }
        }
    }

    override fun onResume() {
        super.onResume()
        HubShortcutsRefresh.bump()
        // Re-apply on every return so toggling the Settings switch takes effect on the next
        // foreground — and so the flag is set BEFORE the app is backgrounded (which is when the
        // recent-apps thumbnail is captured).
        applySecureScreen()
    }

    /** Block screenshots + hide app contents in the recent-apps switcher when the privacy
     *  setting is on (FLAG_SECURE). A one-shot pref read at start/resume — no reactive Flow.
     *  The predicate now follows the app lock when the user has expressed no preference; see
     *  [TokenStore.secureScreenEnabled]. */
    private fun applySecureScreen() {
        window.setSecure(PendingReset.link != null || runBlocking { TokenStore(applicationContext).secureScreenEnabled() })
    }

    override fun onDestroy() {
        // Closed for good, not turned: a reset under way must not come back later with its phrase
        // on screen, however long a background service keeps the process alive.
        if (isFinishing && PendingReset.link?.started == true) PendingReset.close()
        super.onDestroy()
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        takeResetLink(intent)
        takeDoseMember(intent)
        handleIntent(intent)
    }

    /** A tapped dose reminder: once only, or turning the phone would open its sheet again. */
    private fun takeDoseMember(intent: Intent?) {
        doseMemberFromIntent(intent)?.let { com.dossiermd.ui.PendingDose.tapped = it }
    }

    /** A tapped password-reset link (the manifest's verified link). The token is a credential: it
     *  is taken once, removed from the intent the system keeps, and never read back from recents. */
    private fun takeResetLink(intent: Intent?) {
        val link = resetLinkFromIntent(intent) ?: return
        setIntent(Intent(intent).setData(null))
        PendingReset.open(link)
    }

    private fun handleIntent(intent: Intent?) {
        navRouteFromIntent(intent)?.let { PendingNav.route = it }
        DebugRouteEntry.receive(intent?.getStringExtra(DebugRouteEntry.EXTRA_ROUTE))
        // OAuth wearable connect: the provider redirected to dossiermd://oauth-callback?code&state.
        val data = intent?.data
        if (data?.scheme == "dossiermd" && data.host == "oauth-callback") {
            val code = data.getQueryParameter("code")
            val state = data.getQueryParameter("state")
            if (code != null && state != null) {
                com.dossiermd.ui.PendingOAuth.deliver(code, state)
            }
        }
    }

    // Every startActivity and activity-result launch from a screen ends here. Work a screen started
    // before the app locked (a download, say) must not open another app over the lock screen.
    // While an update is required no shell is hidden, so its store link still opens.
    @Deprecated("Deprecated in Java")
    override fun startActivityForResult(intent: Intent, requestCode: Int, options: Bundle?) {
        if (!HiddenShell.hidden) @Suppress("DEPRECATION") super.startActivityForResult(intent, requestCode, options)
    }

    @Deprecated("Deprecated in Java")
    override fun startActivityForResult(intent: Intent, requestCode: Int) {
        if (!HiddenShell.hidden) @Suppress("DEPRECATION") super.startActivityForResult(intent, requestCode)
    }

    // The document scanner opens through an intent sender instead.
    @Deprecated("Deprecated in Java")
    override fun startIntentSenderForResult(
        intent: IntentSender, requestCode: Int, fillInIntent: Intent?,
        flagsMask: Int, flagsValues: Int, extraFlags: Int, options: Bundle?,
    ) {
        if (!HiddenShell.hidden) @Suppress("DEPRECATION") super.startIntentSenderForResult(
            intent, requestCode, fillInIntent, flagsMask, flagsValues, extraFlags, options)
    }

    companion object {
        const val EXTRA_NAV_ROUTE = "nav_route"
        /** Whose due doses a tapped dose reminder is about. */
        const val EXTRA_DOSE_MEMBER = "dose_member"
    }
}

internal fun navRouteFromIntent(intent: Intent?): String? =
    pendingNavDestination(intent?.getStringExtra(MainActivity.EXTRA_NAV_ROUTE))

/** The activity is exported, so only something shaped like an id is taken. It opens a sheet, which
 *  shows nothing for a person this family doesn't have, and logs nothing by itself. */
internal fun doseMemberFromIntent(intent: Intent?): String? =
    intent?.getStringExtra(MainActivity.EXTRA_DOSE_MEMBER)?.takeIf(Regex("[A-Za-z0-9-]{1,128}")::matches)

internal fun resetLinkFromIntent(intent: Intent?): ResetLink? {
    if (intent?.action != Intent.ACTION_VIEW) return null
    if (intent.flags and Intent.FLAG_ACTIVITY_LAUNCHED_FROM_HISTORY != 0) return null
    return resetLinkFromUrl(intent.dataString)
}
