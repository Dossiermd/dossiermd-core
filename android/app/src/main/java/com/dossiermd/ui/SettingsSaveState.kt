// Twins: web/src/lib/settingsSave.ts ↔ Android ui/SettingsSaveState.kt ↔ iOS UI/SettingsSaveState.swift.
package com.dossiermd.ui

import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.launch
import androidx.compose.runtime.getValue
import androidx.compose.runtime.setValue
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.contentDescription

internal enum class SavePhase { idle, saving, saved, failed }
internal class SettingsSaveState<T : Any>(confirmed: T) {
    var confirmed = confirmed; private set
    var attempted: T? = null; private set
    var phase = SavePhase.idle; private set
    var revision = 0L; private set
    private var accepted = 0L
    private var live = true
    fun begin(value: T): Long {
        check(live) { "Settings owner retired" }
        attempted = value
        phase = SavePhase.saving
        return ++revision
    }
    fun succeed(revision: Long, confirmed: T) {
        if (!live || revision > this.revision || revision <= accepted) return
        accepted = revision
        this.confirmed = confirmed
        if (revision == this.revision) {
            attempted = null
            phase = SavePhase.saved
        }
    }
    fun fail(revision: Long) {
        if (live && revision == this.revision && accepted < revision) phase = SavePhase.failed
    }
    fun reconcile(confirmed: T) {
        if (!live) return
        this.confirmed = confirmed
        if (phase == SavePhase.saved) phase = SavePhase.idle
    }
    fun retire() {
        live = false
        revision++
        attempted = null
        phase = SavePhase.idle
    }
}

internal fun withFeatureVisibility(hidden: List<String>, key: String, visible: Boolean): List<String> =
    if (visible) hidden.filter { it != key }
    else if (key in hidden) hidden.toList() else hidden + key

internal class FeatureVisibilityQueue(
    private val current: () -> Boolean,
    private val allowed: (String, Boolean) -> Boolean,
    private val read: suspend () -> List<String>,
    private val patch: suspend (List<String>) -> List<String>,
) {
    private val mutex = kotlinx.coroutines.sync.Mutex()
    private var live = true
    fun retire() { live = false }
    suspend fun set(key: String, visible: Boolean, checkIntent: () -> Unit = {}): Boolean = mutex.withLock {
        fun checkOwner() {
            checkIntent()
            check(live && current()) { "Settings owner retired" }
            check(allowed(key, visible)) { "Feature unavailable" }
        }
        checkOwner()
        val hidden = read()
        checkOwner()
        val next = withFeatureVisibility(hidden, key, visible)
        val confirmed = if (next == hidden) hidden else patch(next)
        checkOwner()
        val actual = key !in confirmed
        check(actual == visible) { "Preference not confirmed" }
        actual
    }
}

/** A control's observable receipt; account/family I/O never enters the medical capture queue. */
internal class SettingsSaveControl<T : Any>(
    confirmed: T,
    private val scope: kotlinx.coroutines.CoroutineScope,
    private val current: () -> Boolean,
    // Twins: web useSettingsSave.queue ↔ iOS SettingsSaveQueue. Shared by overlapping fields.
    private val lock: kotlinx.coroutines.sync.Mutex = kotlinx.coroutines.sync.Mutex(),
    private val write: suspend (T) -> T,
) {
    private val state = SettingsSaveState(confirmed)
    private var authority = confirmed
    private var live = true
    private var snapshot by androidx.compose.runtime.mutableStateOf(0)
    val phase: SavePhase get() { snapshot; return state.phase }
    val attempted: T? get() { snapshot; return state.attempted }
    val value: T get() { snapshot; return if (state.phase == SavePhase.saving) state.attempted!! else state.confirmed }
    fun reconcile(value: T) {
        if (authority != value) {
            authority = value
            if (state.confirmed != value) state.reconcile(value)
            snapshot++
        }
    }
    fun retire() { live = false; state.retire(); snapshot++ }
    fun retry() { state.attempted?.let(::select) }
    fun select(value: T) {
        if (!live || !current()) return
        val revision = state.begin(value)
        snapshot++
        scope.launch {
            lock.withLock {
                if (!live || !current()) return@withLock
                try {
                    val confirmed = kotlinx.coroutines.withTimeout(com.dossiermd.data.offline.OfflinePolicy.FORM_WRITE_DEADLINE_MS) { write(value) }
                    if (live && current()) state.succeed(revision, confirmed)
                } catch (timeout: kotlinx.coroutines.TimeoutCancellationException) {
                    if (live && current()) state.fail(revision)
                } catch (cancelled: kotlinx.coroutines.CancellationException) { throw cancelled }
                catch (_: Exception) { if (live && current()) state.fail(revision) }
                if (live && current()) snapshot++
            }
        }
    }
}

@androidx.compose.runtime.Composable
internal fun <T : Any> rememberSettingsSave(
    vm: MainViewModel, confirmed: T, family: Boolean = false, write: suspend (T) -> T,
): SettingsSaveControl<T> {
    val owner = vm.settingsOwnerKey(family)
    val scope = androidx.compose.runtime.rememberCoroutineScope()
    val latestWrite = androidx.compose.runtime.rememberUpdatedState(write)
    val control = androidx.compose.runtime.remember(owner) {
        SettingsSaveControl(confirmed, scope, { vm.settingsOwnerKey(family) == owner }) { latestWrite.value(it) }
    }
    androidx.compose.runtime.SideEffect { control.reconcile(confirmed) }
    androidx.compose.runtime.DisposableEffect(control) { onDispose { control.retire() } }
    return control
}

@androidx.compose.runtime.Composable
internal fun <T : Any> SaveReceipt(control: SettingsSaveControl<T>, label: String, device: Boolean = false, choice: (T) -> String) {
    val text = when (control.phase) {
        SavePhase.idle -> ""
        SavePhase.saving -> "Saving…"
        SavePhase.saved -> if (device) "Saved on this device" else "Saved"
        SavePhase.failed -> "Couldn't save. Try again."
    }
    if (text.isNotEmpty()) androidx.compose.material3.Text(text, androidx.compose.ui.Modifier.semantics {
        liveRegion = androidx.compose.ui.semantics.LiveRegionMode.Polite
    })
    if (control.phase == SavePhase.failed) control.attempted?.let { attempt ->
        androidx.compose.material3.Text("Retry: ${choice(attempt)}")
        androidx.compose.material3.TextButton(onClick = control::retry, modifier = androidx.compose.ui.Modifier.semantics {
            contentDescription = "Retry $label: ${choice(attempt)}"
        }) { androidx.compose.material3.Text("Try again") }
    }
}

@androidx.compose.runtime.Composable
internal fun SettingsToggle(vm: MainViewModel, label: String, confirmed: Boolean, family: Boolean = false,
    enabled: Boolean = true, write: suspend (Boolean) -> Boolean) {
    val control = rememberSettingsSave(vm, confirmed, family, write)
    ToggleRow(label, control.value, enabled = enabled) { control.select(it) }
    SaveReceipt(control, label) { if (it) "On" else "Off" }
}

@androidx.compose.runtime.Composable
internal fun SettingsChips(vm: MainViewModel, label: String, confirmed: String, options: List<Pair<String, String>>,
    family: Boolean = false, enabled: Boolean = true, write: suspend (String) -> String) {
    val control = rememberSettingsSave(vm, confirmed, family, write)
    MutedText(label)
    ChipRow(options, control.value, enabled = enabled) { control.select(it) }
    SaveReceipt(control, label) { value -> options.firstOrNull { it.first == value }?.second ?: value }
}
