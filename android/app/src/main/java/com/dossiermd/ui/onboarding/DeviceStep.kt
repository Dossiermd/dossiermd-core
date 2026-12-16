package com.dossiermd.ui.onboarding

import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material3.Button
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.health.connect.client.PermissionController
import com.dossiermd.ui.MutedText
import com.dossiermd.ui.RecapItem

// TWIN: web/src/components/onboarding/DeviceStep.tsx ↔ iOS Screens/OnboardingSteps*.swift.
//
// Android has no outside redirect: Health Connect's permission sheet opens on top of the app and
// returns here, so (unlike web) this step needs no resume marker. Cloud connectors (Withings,
// Oura, …) hand the person to a browser and back through the Integrations deep link, which cannot
// be done inside a wizard sheet, so they are named and left to Integrations.

enum class DeviceGrant { NONE, SOME, ALL }

const val DEVICE_CLOUD_NOTE =
    "Watches, scales and other services (such as Withings or Oura) connect from Integrations in the menu."
const val DEVICE_NOT_INSTALLED = "Health Connect is not installed on this phone."
const val DEVICE_NEEDS_UPDATE = "Health Connect needs an update before it can be used."
const val DEVICE_NOT_EDITABLE = "Connecting a device is not available on this account."

/** How much of what we asked Health Connect for was granted. */
fun deviceGrant(granted: Set<String>, requested: Set<String>): DeviceGrant = when {
    requested.isNotEmpty() && granted.containsAll(requested) -> DeviceGrant.ALL
    granted.any { it in requested } -> DeviceGrant.SOME
    else -> DeviceGrant.NONE
}

/** The recap line for a granted connection; nothing when nothing was granted. */
fun deviceRecap(grant: DeviceGrant): RecapItem? = when (grant) {
    DeviceGrant.NONE -> null
    DeviceGrant.SOME -> RecapItem("device", "health_connect", "Health Connect connected (some data)", "integrations")
    DeviceGrant.ALL -> RecapItem("device", "health_connect", "Health Connect connected", "integrations")
}

/** One plain line for the connection state. */
fun deviceStatusLine(available: Boolean, needsUpdate: Boolean, grant: DeviceGrant): String = when {
    !available && needsUpdate -> DEVICE_NEEDS_UPDATE
    !available -> DEVICE_NOT_INSTALLED
    grant == DeviceGrant.ALL -> "Connected."
    grant == DeviceGrant.SOME -> "Connected for some data. You can allow more later from Integrations."
    else -> "Not connected yet."
}

/** "Connect a device": asks for Health Connect access inline, starts a first sync, and lets the
 *  person continue once something is granted. */
@Composable
internal fun DeviceStep(scope: FollowUpScope) {
    val health = scope.vm.repo.health
    val requested = health.permissions
    val available = remember { health.isAvailable() }
    val needsUpdate = remember { health.needsProviderUpdate() }
    var grant by remember { mutableStateOf(DeviceGrant.NONE) }
    // Already allowed earlier (Integrations, or a previous run): show it as connected.
    LaunchedEffect(available) {
        if (available) grant = runCatching { deviceGrant(health.getGrantedPermissions(), requested) }.getOrDefault(DeviceGrant.NONE)
    }
    val launcher = rememberLauncherForActivityResult(PermissionController.createRequestPermissionResultContract()) { granted ->
        grant = deviceGrant(granted, requested)
        if (grant != DeviceGrant.NONE) scope.vm.syncHealth(scope.session)
    }
    val canConnect = available && scope.session.canEdit && scope.selfId.isNotBlank()

    MutedText(deviceStatusLine(available, needsUpdate, grant))
    if (!scope.session.canEdit) MutedText(DEVICE_NOT_EDITABLE)
    if (available && grant != DeviceGrant.ALL) {
        OutlinedButton(
            onClick = { launcher.launch(requested) },
            enabled = canConnect,
            modifier = Modifier.fillMaxWidth(),
        ) { Text("Connect Health Connect") }
    }
    MutedText(DEVICE_CLOUD_NOTE)
    if (grant != DeviceGrant.NONE) {
        Button(
            onClick = { deviceRecap(grant)?.let(scope.addRecap); scope.onDone() },
            modifier = Modifier.fillMaxWidth(),
        ) { Text("Continue") }
    }
}
