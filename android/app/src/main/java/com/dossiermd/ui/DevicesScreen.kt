package com.dossiermd.ui

import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import com.dossiermd.ui.design.Button
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.PhoneAndroid
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import com.dossiermd.data.DeviceOut
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.ui.design.CentredState
import com.dossiermd.ui.design.FormDialog
import com.dossiermd.ui.design.ListDetailLayout
import com.dossiermd.ui.design.ListReadError
import com.dossiermd.ui.design.ListReadLoading
import com.dossiermd.ui.design.OutlinedButton
import com.dossiermd.ui.design.RecordListBody
import com.dossiermd.ui.design.RecordRow
import com.dossiermd.ui.design.RecordSection
import com.dossiermd.ui.design.RowTrail
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.isTwoPane
import com.dossiermd.ui.design.WriteError
import com.dossiermd.ui.theme.Tone
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.launch

private data class DevicesUiOwner(
    val repository: DossierMDRepository,
    val accountId: String,
    val familyId: String,
    val role: String,
    val sessionGeneration: Long?,
)

@Composable
fun DevicesScreen(vm: MainViewModel, onBack: (() -> Unit)? = null) {
    DevicesOwner(vm = vm, standalone = true, onBack = onBack)
}

@Composable
private fun DevicesOwner(
    vm: MainViewModel,
    standalone: Boolean,
    onBack: (() -> Unit)?,
) {
    if (vm.locked) return
    val session = (vm.auth as? AuthState.LoggedIn)?.session ?: return
    val owner = DevicesUiOwner(
        repository = vm.repo,
        accountId = session.me.id,
        familyId = session.activeFamilyId,
        role = session.role,
        sessionGeneration = sessionGeneration(vm.repo),
    )
    // Device metadata and action state belong to the complete authenticated owner. Disposing this
    // subtree synchronously prevents a previous account, unit, role or repository from lingering.
    key(owner) {
        DevicesAuthorizationOwner(vm, owner, standalone, onBack)
    }
}

private suspend fun <T> devicesOwnedRequest(
    onAuthorizationError: (Throwable) -> Boolean,
    isCurrentOwner: () -> Boolean,
    request: suspend () -> T,
): T = try {
    if (!isCurrentOwner()) throw CancellationException("Device owner changed")
    request().also {
        currentCoroutineContext().ensureActive()
        if (!isCurrentOwner()) throw CancellationException("Device owner changed")
    }
} catch (cancelled: CancellationException) {
    throw cancelled
} catch (error: Exception) {
    // A transport may finish in NonCancellable; an obsolete owner must not publish its result.
    currentCoroutineContext().ensureActive()
    if (!isCurrentOwner()) throw CancellationException("Device owner changed")
    onAuthorizationError(error)
    throw error
}

@Composable
private fun DevicesAuthorizationOwner(
    vm: MainViewModel,
    owner: DevicesUiOwner,
    standalone: Boolean,
    onBack: (() -> Unit)?,
) {
    var authorizationFailure by remember { mutableStateOf<Pair<Throwable, Long>?>(null) }
    var authorizationGeneration by remember { mutableStateOf(0) }
    val rejection = authorizationFailure
    if (rejection != null) {
        val errorContent: @Composable () -> Unit = {
            ListReadError(
                title = "Could not load devices",
                description = "Access to signed-in devices was rejected. Retry before showing protected device details again.",
                error = rejection.first,
                attemptedAt = rejection.second,
                onRetry = {
                    authorizationFailure = null
                    authorizationGeneration++
                },
            )
        }
        if (standalone) {
            ScreenColumn(
                "Devices",
                eyebrow = "More · System",
                intro = "Where you're signed in",
                onBack = onBack,
            ) { errorContent() }
        } else {
            errorContent()
        }
        return
    }

    key(authorizationGeneration) {
        val claimedGeneration = authorizationGeneration
        val rejectIfUnauthorized: (Throwable) -> Boolean = { error ->
            val rejected = OfflinePolicy.isSessionRejected(error)
            if (rejected && authorizationGeneration == claimedGeneration) {
                authorizationFailure = error to System.currentTimeMillis()
            }
            rejected
        }
        DevicesContent(
            vm = vm,
            owner = owner,
            standalone = standalone,
            onBack = onBack,
            authorizationGeneration = claimedGeneration,
            onAuthorizationError = rejectIfUnauthorized,
        )
    }
}

@Composable
private fun DevicesContent(
    vm: MainViewModel,
    owner: DevicesUiOwner,
    standalone: Boolean,
    onBack: (() -> Unit)?,
    authorizationGeneration: Int,
    onAuthorizationError: (Throwable) -> Boolean,
) {
    val scope = rememberCoroutineScope()
    val isCurrentOwner = {
        val current = (vm.auth as? AuthState.LoggedIn)?.session
        !vm.locked && vm.repo === owner.repository && current != null && current.me.id == owner.accountId &&
            current.activeFamilyId == owner.familyId && current.role == owner.role &&
            owner.repository.tokens.refreshOwner()?.generation == owner.sessionGeneration
    }
    var signedOutEverywhere by remember { mutableStateOf(false) }
    if (signedOutEverywhere) return
    var refresh by remember { mutableStateOf(0) }
    val devices by load(refresh to DevicesRefresh.version) {
        devicesOwnedRequest(onAuthorizationError, isCurrentOwner) { owner.repository.api.devices() }
    }
    var confirmAll by remember { mutableStateOf(false) }
    val apiKeysAvailable = (vm.auth as? AuthState.LoggedIn)?.session?.flag("public_api") == true
    val assistantsAvailable = (vm.auth as? AuthState.LoggedIn)?.session?.flag("mcp_connector") == true
    val apiTokens by key(confirmAll, apiKeysAvailable) {
        load(confirmAll to apiKeysAvailable) {
            if (confirmAll && apiKeysAvailable) owner.repository.api.apiTokens()
            else emptyList()
        }
    }
    // Twins: web SecurityCards.tsx and iOS SecurityScreen.swift; read failures only omit the note.
    val hasLiveApiKey = confirmAll && apiKeysAvailable && apiTokens?.getOrNull()?.any {
        it.revoked_at == null && !isApiTokenExpired(it)
    } == true
    var pendingDeviceId by remember { mutableStateOf<String?>(null) }
    var deviceMessage by remember { mutableStateOf<Pair<String, String>?>(null) }
    var notice by remember { mutableStateOf<String?>(null) }
    var signOutAllBusy by remember { mutableStateOf(false) }
    var signOutAllError by remember { mutableStateOf<String?>(null) }
    var selectedDeviceId by rememberSaveable(
        owner.repository,
        owner.accountId,
        owner.familyId,
        owner.role,
        owner.sessionGeneration,
        authorizationGeneration,
    ) { mutableStateOf<String?>(null) }

    val deviceList = devices?.getOrNull()
    val selectedDevice = deviceList?.firstOrNull { it.id == selectedDeviceId }
    SideEffect {
        // A restored ID may wait for the first response, but it never resolves outside that list.
        if (devices?.isSuccess == true && selectedDeviceId != selectedDevice?.id) {
            selectedDeviceId = null
        }
    }

    fun signOut(device: DeviceOut) {
        if (pendingDeviceId != null || signOutAllBusy || device.current == true) return
        val targetId = device.id
        pendingDeviceId = targetId
        if (deviceMessage?.first == targetId) deviceMessage = null
        scope.launch {
            val outcome = runCatching {
                devicesOwnedRequest(onAuthorizationError, isCurrentOwner) {
                    owner.repository.api.revokeDevice(targetId)
                }
            }
            val error = outcome.exceptionOrNull()
            if (error is CancellationException) throw error
            if (pendingDeviceId == targetId) pendingDeviceId = null
            if (outcome.isSuccess) {
                if (selectedDeviceId == targetId) selectedDeviceId = null
                refresh++
                notice = "Device signed out."
                if (deviceMessage?.first == targetId) deviceMessage = null
            } else if (!OfflinePolicy.isSessionRejected(error)) {
                deviceMessage = targetId to (securityHoldMessage(error) ?: "Could not sign out the device. Try again.")
            }
        }
    }

    val twoPane = standalone && isTwoPane()
    val list: @Composable () -> Unit = {
        val content: @Composable () -> Unit = {
            DevicesListContent(
                devices = devices,
                selectedDeviceId = selectedDeviceId,
                twoPane = twoPane,
                busy = pendingDeviceId != null || signOutAllBusy,
                message = notice,
                onRetry = { refresh++ },
                onSelect = { selectedDeviceId = it },
                onSignOutEverywhere = {
                    signOutAllError = null
                    confirmAll = true
                },
            )
        }
        if (standalone) {
            ScreenColumn(
                "Devices",
                eyebrow = "More · System",
                intro = "Where you're signed in",
                onBack = onBack,
            ) { content() }
        } else {
            content()
        }
    }
    val detail: @Composable () -> Unit = {
        val device = selectedDevice
        if (device == null) {
            CentredState {
                Text("Select a device", style = MaterialTheme.typography.headlineSmall)
            }
        } else {
            key(device.id) {
                DeviceInlineDetail(
                    device = device,
                    reference = deviceRowReference(device, deviceList.orEmpty()),
                    busy = pendingDeviceId == device.id,
                    actionsBlocked = pendingDeviceId != null || signOutAllBusy,
                    message = deviceMessage?.takeIf { it.first == device.id }?.second,
                    onSignOut = { signOut(device) },
                )
            }
        }
    }

    if (twoPane) {
        ListDetailLayout(list = list, detail = detail)
    } else {
        list()
        selectedDevice?.let { device ->
            DeviceDialog(
                device = device,
                reference = deviceRowReference(device, deviceList.orEmpty()),
                busy = pendingDeviceId == device.id,
                actionsBlocked = pendingDeviceId != null || signOutAllBusy,
                message = deviceMessage?.takeIf { it.first == device.id }?.second,
                onDismiss = { selectedDeviceId = null },
                onSignOut = { signOut(device) },
            )
        }
    }

    // Read while the list is on screen, so the question opens with its answer.
    val signOutQueue = remember(owner.repository) { runCatching { owner.repository.offlineQueue() }.getOrNull() }
    val queuedOnSignOut = rememberQueuedWriteCount(signOutQueue)
    if (confirmAll) {
        FormDialog(
            onDismissRequest = {
                if (!signOutAllBusy) {
                    confirmAll = false
                    signOutAllError = null
                }
            },
            title = { Text("Sign out everywhere?") },
            text = {
                Column {
                    Text("Every device — including this one — is signed out immediately. You'll need to sign in again.")
                    if (hasLiveApiKey) Text("This doesn't revoke your API keys — you can revoke them in Settings.")
                    if (assistantsAvailable) Text(SIGN_OUT_EVERYWHERE_ASSISTANTS_NOTE)
                    SignOutQueueNote(queuedOnSignOut)
                    signOutAllError?.let { WriteError(it) }
                }
            },
            confirmButton = {
                TextButton(
                    enabled = !signOutAllBusy,
                    onClick = {
                        if (signOutAllBusy) return@TextButton
                        signOutAllBusy = true
                        signOutAllError = null
                        scope.launch {
                            val outcome = runCatching {
                                devicesOwnedRequest(onAuthorizationError, isCurrentOwner) {
                                    owner.repository.api.revokeAllDevices()
                                }
                            }
                            val error = outcome.exceptionOrNull()
                            if (error is CancellationException) throw error
                            signOutAllBusy = false
                            if (outcome.isSuccess) {
                                confirmAll = false
                                signedOutEverywhere = true
                                vm.logout()
                            } else if (!OfflinePolicy.isSessionRejected(error)) {
                                signOutAllError = securityHoldMessage(error) ?: "Could not sign out everywhere. Try again."
                            }
                        }
                    },
                ) { Text("Sign out everywhere", color = MaterialTheme.colorScheme.error) }
            },
            dismissButton = {
                TextButton(
                    onClick = {
                        confirmAll = false
                        signOutAllError = null
                    },
                    enabled = !signOutAllBusy,
                ) { Text("Cancel") }
            },
        )
    }
}

@Composable
private fun DevicesListContent(
    devices: Result<List<DeviceOut>>?,
    selectedDeviceId: String?,
    twoPane: Boolean,
    busy: Boolean,
    message: String?,
    onRetry: () -> Unit,
    onSelect: (String) -> Unit,
    onSignOutEverywhere: () -> Unit,
) {
    message?.let { MutedText(it) }
    ListState(
        devices,
        empty = "No signed-in devices recorded yet.",
        emptyContent = {
            EmptyState(
                Icons.Outlined.PhoneAndroid,
                "No signed-in devices recorded yet.",
                "Devices appear here after this account is used to sign in.",
            )
        },
        loadingContent = { ListReadLoading("Loading signed-in devices") },
        errorContent = { error ->
            ListReadError(
                title = "Could not load devices",
                description = "The device list is unavailable right now. Nothing has been signed out.",
                error = error,
                attemptedAt = null,
                onRetry = onRetry,
            )
        },
        animateLoadingTransition = true,
    ) { list ->
        val sections = listOf(
            "This device" to list.filter { it.current == true },
            "Other devices" to list.filter { it.current != true },
        )
        RecordListBody(
            sections.filter { it.second.isNotEmpty() }.map { (label, rows) ->
                RecordSection(
                    label,
                    rows.map { device ->
                        RecordRow(
                            device.label,
                            deviceHistoryLines(device, deviceRowReference(device, list)).joinToString("\n"),
                            if (device.current == true) {
                                RowTrail.Tag("This device", Tone.TEAL)
                            } else {
                                RowTrail.Chevron
                            },
                            onClick = { onSelect(device.id) },
                            selected = if (twoPane) selectedDeviceId == device.id else null,
                            subtitleMaxLines = Int.MAX_VALUE,
                        )
                    },
                )
            },
        )
    }
    MutedText(
        "Signing out another device ends its session immediately.",
    )
    OutlinedButton(
        onClick = onSignOutEverywhere,
        enabled = !busy,
        modifier = Modifier.fillMaxWidth(),
    ) { Text("Sign out everywhere") }
}

// Twins: web SecurityCards.tsx ↔ iOS SecurityScreen.swift; dates use the account formatter.
internal fun deviceHistoryLines(device: DeviceOut, reference: String?): List<String> = listOfNotNull(
    devicePlatformName(device.platform) ?: "Unknown platform",
    reference?.let { "Device reference $it" },
    deviceSoftwareLine(device.os_name, device.browser_name),
    "First seen ${fmtDateTime(device.created_at)}",
    "Last active ${fmtDateTime(device.last_seen_at)}",
    deviceIpLine(device.last_ip, device.ip_source),
)

@Composable
private fun DeviceDetails(device: DeviceOut, message: String?, reference: String?) {
    Column {
        deviceHistoryLines(device, reference).forEach { MutedText(it) }
        if (device.current == true) MutedText("This device")
        message?.let { Text(it) }
    }
}

@Composable
private fun DeviceInlineDetail(
    device: DeviceOut,
    reference: String?,
    busy: Boolean,
    actionsBlocked: Boolean,
    message: String?,
    onSignOut: () -> Unit,
) {
    ScreenColumn(device.label, eyebrow = "More · System · Devices") {
        DeviceDetails(device, message, reference)
        if (device.current != true) {
            OutlinedButton(
                enabled = !actionsBlocked,
                onClick = onSignOut,
                modifier = Modifier.fillMaxWidth().semantics {
                    contentDescription = "Sign out ${device.label}" +
                        (reference?.let { ", Device reference $it" } ?: "")
                },
            ) { Text(if (busy) "Signing out…" else "Sign out") }
        }
    }
}

@Composable
private fun DeviceDialog(
    device: DeviceOut,
    reference: String?,
    busy: Boolean,
    actionsBlocked: Boolean,
    message: String?,
    onDismiss: () -> Unit,
    onSignOut: () -> Unit,
) {
    FormSheet(
        busy = busy,
        onDismissRequest = { if (!busy) onDismiss() },
        title = { Text(device.label) },
        text = { Column(Modifier.verticalScroll(rememberScrollState())) { DeviceDetails(device, message, reference) } },
        confirmButton = {
            if (device.current != true) {
                Button(
                    enabled = !actionsBlocked,
                    onClick = onSignOut,
                    modifier = Modifier.semantics {
                        contentDescription = "Sign out ${device.label}" +
                            (reference?.let { ", Device reference $it" } ?: "")
                    },
                ) {
                    Text(if (busy) "Signing out…" else "Sign out")
                }
            }
        },
        dismissButton = {
            TextButton(onClick = onDismiss, enabled = !busy) { Text("Close") }
        },
    )
}

/** Friendly platform label — twin of the web DevicesCard `platformName`. */
internal fun devicePlatformName(p: String?): String? = when (p) {
    "android" -> "Android"
    "ios" -> "iPhone / iPad"
    "web" -> "Web"
    else -> null
}
