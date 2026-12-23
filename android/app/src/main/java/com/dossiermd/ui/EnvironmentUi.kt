package com.dossiermd.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.RadioButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.dossiermd.BuildConfig
import com.dossiermd.data.ApiEnv
import com.dossiermd.data.ServerAddressCopy
import com.dossiermd.ui.design.AlertDialog
import com.dossiermd.ui.design.DossierTextField
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType

/** Small persistent environment chip (mirrors [ViewOnlyBadge]) shown on the auth screens AND
 *  in the shell's status strip — one concept, one component — whenever
 *  [com.dossiermd.data.environmentBadge] flags the active environment, so a tester can never
 *  mistake which server they're on. In a debug build that is EVERY environment, so the label
 *  is not necessarily a non-production one. */
@Composable
fun EnvironmentBadge(label: String) {
    Text(
        label,
        style = MaterialTheme.typography.labelSmall,
        fontWeight = FontWeight.SemiBold,
        color = MaterialTheme.colorScheme.onErrorContainer,
        modifier = Modifier
            .semantics { contentDescription = "Connected to the $label server" }
            .clip(RoundedCornerShape(50))
            .background(MaterialTheme.colorScheme.errorContainer)
            .padding(horizontal = 8.dp, vertical = 2.dp),
    )
}

/** The sign-in form's last line: which server the form signs in to, and the way to change it. */
@Composable
internal fun ServerLine(vm: MainViewModel, onClick: () -> Unit) {
    Row(
        Modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp))
            .clickable(enabled = !vm.loggingIn, role = Role.Button, onClick = onClick)
            .heightIn(min = 48.dp).testTag("server.line"),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Text(
            // An own server's address is always shown in full: the person must see where the password goes.
            vm.ownServerHost?.let(ServerAddressCopy::signingInTo) ?: "Server: ${vm.apiEnv.label}",
            style = MaterialTheme.typography.bodyMedium,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            modifier = Modifier.weight(1f),
        )
        Text("Change", style = MaterialTheme.typography.labelLarge, color = MaterialTheme.colorScheme.primary)
    }
    // ADR-0066: this warning stands where the password is typed.
    if (vm.ownServerHost != null) AuthNote(ServerAddressCopy.trust_warning)
}

/**
 * The server choice (logged-out only):
 * - the two regions (Europe & UK default) and "Your own server", which opens [OwnServerDialog] to
 *   type a self-hosted server's address. While the own server is chosen its host is shown plainly,
 *   with [ServerAddressCopy.trust_warning];
 * - the app-version line, which doubles as the hidden unlock: 7 taps opens the FULL picker
 *   (incl. Staging, + Dev in debug builds). The unlock is per-visit, never persisted.
 */
@Composable
internal fun ServerStep(vm: MainViewModel, onBack: () -> Unit) {
    val current = vm.apiEnv
    var taps by remember { mutableIntStateOf(0) }
    var pickerOpen by remember { mutableStateOf(false) }
    var ownServerOpen by remember { mutableStateOf(false) }
    AuthStep("Choose your server", onBack, "Your account and records stay on the server you pick. Accounts are not shared between servers.") {
        Column(Modifier.selectableGroup()) {
            ApiEnv.REGIONS.forEach { region ->
                ServerRow(region.label, selected = current == region) { vm.switchEnvironment(region) }
            }
            ServerRow(ServerAddressCopy.own_server_label, selected = current == ApiEnv.CUSTOM, Modifier.testTag("server.own")) {
                vm.clearOwnServerError()
                ownServerOpen = true
            }
        }
        vm.ownServerHost?.let { host ->
            Text(
                ServerAddressCopy.signingInTo(host),
                style = MaterialTheme.typography.bodyMedium,
                fontWeight = FontWeight.SemiBold,
                modifier = Modifier.testTag("server.host"),
            )
            AuthNote(ServerAddressCopy.trust_warning)
        }
        AuthButton("Done", enabled = true, onClick = onBack)
        AuthNote("Your records are encrypted in storage. Access for processing is controlled and audited.")
        AuthNote(
            "Version ${BuildConfig.VERSION_NAME}",
            Modifier.clickable {
                taps += 1
                if (taps >= 7) {
                    taps = 0
                    pickerOpen = true
                }
            }.padding(vertical = 4.dp),
        )
    }
    if (pickerOpen) {
        EnvironmentPickerDialog(
            current = current,
            onPick = {
                pickerOpen = false
                vm.switchEnvironment(it)
            },
            onDismiss = { pickerOpen = false },
        )
    }
    if (ownServerOpen) {
        OwnServerDialog(
            initial = vm.ownServerHost.orEmpty(),
            checking = vm.ownServerChecking,
            error = vm.ownServerError,
            onConnect = { input -> vm.connectOwnServer(input) { ownServerOpen = false } },
            onDismiss = { if (!vm.ownServerChecking) ownServerOpen = false },
        )
    }
}

@Composable
private fun ServerRow(label: String, selected: Boolean, modifier: Modifier = Modifier, onClick: () -> Unit) = Row(
    modifier.fillMaxWidth().selectable(selected, role = Role.RadioButton, onClick = onClick).heightIn(min = 48.dp),
    verticalAlignment = Alignment.CenterVertically,
    horizontalArrangement = Arrangement.spacedBy(12.dp),
) {
    RadioButton(selected = selected, onClick = null)
    Text(label, style = MaterialTheme.typography.bodyLarge)
}

/** "Connect to your own server": the address, the trust warning, and Connect, which checks the
 *  server before choosing it. TWIN: iOS Screens/OwnServerSheet.swift. */
@Composable
internal fun OwnServerDialog(
    initial: String,
    checking: Boolean,
    error: String?,
    onConnect: (String) -> Unit,
    onDismiss: () -> Unit,
) {
    var address by remember { mutableStateOf(initial) }
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(ServerAddressCopy.dialog_title) },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(ServerAddressCopy.dialog_body, style = MaterialTheme.typography.bodyMedium)
                DossierTextField(
                    value = address,
                    label = ServerAddressCopy.address_label,
                    onChange = { address = it },
                    modifier = Modifier.fillMaxWidth().testTag("server.address"),
                    enabled = !checking,
                    placeholder = ServerAddressCopy.address_placeholder,
                    keyboardType = KeyboardType.Uri,
                    imeAction = ImeAction.Go,
                    keyboardActions = KeyboardActions(onGo = { onConnect(address) }),
                )
                Text(
                    ServerAddressCopy.trust_warning,
                    style = MaterialTheme.typography.bodySmall,
                    fontWeight = FontWeight.SemiBold,
                )
                error?.let {
                    Text(
                        it,
                        color = MaterialTheme.colorScheme.error,
                        style = MaterialTheme.typography.bodySmall,
                        modifier = Modifier
                            .semantics { liveRegion = LiveRegionMode.Polite }
                            .testTag("server.error"),
                    )
                }
            }
        },
        confirmButton = {
            TextButton(
                onClick = { onConnect(address) },
                enabled = !checking,
                modifier = Modifier.testTag("server.connect"),
            ) { Text(if (checking) ServerAddressCopy.checking else ServerAddressCopy.connect) }
        },
        dismissButton = {
            TextButton(onClick = onDismiss, enabled = !checking) { Text(ServerAddressCopy.cancel) }
        },
    )
}

/** The full (unlocked) environment picker — the fixed allowlist only, no free-text entry. */
@Composable
private fun EnvironmentPickerDialog(
    current: ApiEnv,
    onPick: (ApiEnv) -> Unit,
    onDismiss: () -> Unit,
) {
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("Choose server") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
                ApiEnv.available().forEach { env ->
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(4.dp),
                        modifier = Modifier
                            .fillMaxWidth()
                            .clip(RoundedCornerShape(8.dp))
                            .clickable { onPick(env) }
                            .padding(vertical = 2.dp),
                    ) {
                        RadioButton(selected = env == current, onClick = { onPick(env) })
                        Column {
                            Text(env.label, style = MaterialTheme.typography.bodyMedium)
                            Text(
                                env.baseUrl,
                                style = MaterialTheme.typography.labelSmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                    }
                }
            }
        },
        confirmButton = { TextButton(onClick = onDismiss) { Text("Close") } },
    )
}
