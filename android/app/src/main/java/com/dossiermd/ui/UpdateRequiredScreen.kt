package com.dossiermd.ui

import android.content.ActivityNotFoundException
import android.content.Context
import android.content.Intent
import android.net.Uri
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.SystemUpdate
import androidx.compose.material3.Button
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.dossiermd.data.ClientUpgradeState
import com.dossiermd.data.UPDATE_REQUIRED_BODY_ANDROID
import com.dossiermd.data.UPDATE_REQUIRED_CHECK_AGAIN
import com.dossiermd.data.UPDATE_REQUIRED_CHECK_FAILED
import com.dossiermd.data.UPDATE_REQUIRED_KEPT_NOTE
import com.dossiermd.data.UPDATE_REQUIRED_OPEN_STORE_ANDROID
import com.dossiermd.data.UPDATE_REQUIRED_STILL
import com.dossiermd.data.UPDATE_REQUIRED_TITLE
import com.dossiermd.data.UPDATE_REQUIRED_VIEW_OFFLINE
import kotlinx.coroutines.launch

/** The Play listing of THIS app, built from its own package name, never from anything a server
 *  sent: the store app first, the web listing when no store app handles it. */
internal fun storeListingUris(packageName: String): List<String> = listOf(
    "market://details?id=$packageName",
    "https://play.google.com/store/apps/details?id=$packageName",
)

private fun openStoreListing(context: Context) {
    for (uri in storeListingUris(context.packageName)) {
        try {
            context.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(uri)).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
            return
        } catch (_: ActivityNotFoundException) {
            // Try the next one; with neither there is nothing to open.
        }
    }
}

/**
 * The ONE blocking "Update required" screen (ADR-0062), shown by [AppRootContent] instead of
 * everything else while [ClientUpgradeState] is set. It ends no session and clears nothing: it
 * only opens the store or asks again. [check] re-reads `/client-policy`: false (supported) clears
 * the state, true keeps it with [UPDATE_REQUIRED_STILL], null (could not read) shows
 * [UPDATE_REQUIRED_CHECK_FAILED]. [canViewOffline] true adds "View offline copy", which sets
 * [ClientUpgradeState.viewingOffline] and nothing else. No BackHandler: system back leaves the app, never this screen.
 * Copy twins: `tests/fixtures/client_signal_v1.json` ↔ web ↔ iOS.
 */
@Composable
internal fun UpdateRequiredScreen(
    check: suspend () -> Boolean?,
    onOpenStore: ((Context) -> Unit) = ::openStoreListing,
    canViewOffline: suspend () -> Boolean = { false },
) {
    // Offered only when there is something to view (a session and its saved copy on this device).
    val offlineCopy by produceState(false) { value = canViewOffline() }
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var checking by remember { mutableStateOf(false) }
    var result by remember { mutableStateOf<String?>(null) }
    BoxWithConstraints(Modifier.fillMaxSize().testTag("update.required")) {
        Column(
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.spacedBy(16.dp, Alignment.CenterVertically),
            modifier = Modifier.fillMaxWidth()
                .verticalScroll(rememberScrollState())
                .heightIn(min = maxHeight)
                .padding(32.dp),
        ) {
            Box(
                modifier = Modifier
                    .size(72.dp)
                    .clip(CircleShape)
                    .background(MaterialTheme.colorScheme.secondaryContainer),
                contentAlignment = Alignment.Center,
            ) {
                Icon(
                    Icons.Outlined.SystemUpdate,
                    contentDescription = null,
                    modifier = Modifier.size(34.dp),
                    tint = MaterialTheme.colorScheme.primary,
                )
            }
            Text(
                UPDATE_REQUIRED_TITLE,
                style = MaterialTheme.typography.titleLarge.copy(fontSize = 23.sp, lineHeight = 27.6.sp),
                color = MaterialTheme.colorScheme.onSurface,
                fontWeight = FontWeight.SemiBold,
                modifier = Modifier.semantics { heading() },
            )
            Text(
                UPDATE_REQUIRED_BODY_ANDROID,
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurface,
                textAlign = TextAlign.Center,
            )
            Text(
                UPDATE_REQUIRED_KEPT_NOTE,
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                textAlign = TextAlign.Center,
            )
            Button(
                onClick = { onOpenStore(context) },
                shape = com.dossiermd.ui.theme.ControlShape,
                modifier = Modifier.testTag("update.store"),
            ) {
                Text(UPDATE_REQUIRED_OPEN_STORE_ANDROID)
            }
            TextButton(
                enabled = !checking,
                onClick = {
                    checking = true
                    result = null
                    scope.launch {
                        try {
                            val below = check()
                            if (below == false) ClientUpgradeState.clear()
                            result = when (below) {
                                true -> UPDATE_REQUIRED_STILL
                                null -> UPDATE_REQUIRED_CHECK_FAILED
                                false -> null
                            }
                        } finally {
                            checking = false
                        }
                    }
                },
                modifier = Modifier.testTag("update.check"),
            ) { Text(UPDATE_REQUIRED_CHECK_AGAIN) }
            if (offlineCopy) {
                TextButton(
                    onClick = {
                        // The app's existing known-offline mode: every read is served from the vault.
                        OfflineState.markOffline(null)
                        ClientUpgradeState.viewOffline()
                    },
                    modifier = Modifier.testTag("update.offline"),
                ) { Text(UPDATE_REQUIRED_VIEW_OFFLINE) }
            }
            Box(Modifier.semantics { liveRegion = LiveRegionMode.Polite }) {
                result?.let {
                    Text(
                        it,
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onSurface,
                        textAlign = TextAlign.Center,
                        modifier = Modifier.testTag("update.result"),
                    )
                }
            }
        }
    }
}
