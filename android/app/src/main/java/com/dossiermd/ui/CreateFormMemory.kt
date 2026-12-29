package com.dossiermd.ui

import android.app.Activity
import android.content.ContextWrapper
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.platform.LocalContext
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import androidx.lifecycle.viewmodel.compose.viewModel
import com.dossiermd.data.DossierMDRepository
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
import kotlinx.coroutines.flow.collect

/** One store entry per navigation owner; retired forms leave the in-memory registry. */
internal class CreateFormMemoryStore : ViewModel() {
    private val forms = mutableMapOf<String, CreateFormMemory>()

    fun get(id: String): CreateFormMemory = forms.getOrPut(id) {
        CreateFormMemory(viewModelScope) { forms.remove(id) }
    }

    /** The live form under [id], or null — never creates one (a restored id may name nothing). */
    fun peek(id: String): CreateFormMemory? = forms[id]

    override fun onCleared() { forms.values.toList().forEach { it.clearForm() } }
}

/** Configuration and person-switch retention. PHI and callbacks stay in ViewModel-owned memory,
 * never a Bundle, SavedStateHandle, preferences or disk. Normal navigation and session teardown
 * erase them; a switch of person inside the launcher only hides one.
 * TWIN: iOS retained CreateSubmit owners / web launcher-owned useFormWrite. */
internal class CreateFormMemory(parentScope: CoroutineScope, private var onClear: (() -> Unit)?) {
    private val scope = CoroutineScope(parentScope.coroutineContext + SupervisorJob(parentScope.coroutineContext[Job]))
    private val states = mutableMapOf<String, Any>()
    private val resets = mutableMapOf<String, () -> Unit>()
    private val writes = mutableMapOf<String, FormWriteState>()
    private var repository: DossierMDRepository? = null
    private var familyId = ""
    private var scopeOwner: Any? = null
    private var generation: Long? = null
    private var boundary: Job? = null
    var retired = false
        private set

    /** Bound to exactly this repository, family, owner and login ([com.dossiermd.data.TokenStore.formEpoch]). */
    fun boundTo(repo: DossierMDRepository, family: String, owner: Any): Boolean = !retired &&
        repository === repo && familyId == family && scopeOwner == owner && generation == repo.tokens.formEpoch.value

    fun bind(repo: DossierMDRepository, family: String, owner: Any) {
        if (repository != null || retired) return
        repository = repo; familyId = family; scopeOwner = owner; generation = repo.tokens.formEpoch.value
        val revision = repo.tokens.formEpoch.value
        boundary = scope.launch(start = CoroutineStart.UNDISPATCHED) {
            repo.tokens.formEpoch.collect { if (it != revision) clearForm() }
        }
    }

    @Suppress("UNCHECKED_CAST")
    fun <T> state(name: String, initial: () -> T): MutableState<T> {
        val state = states.getOrPut(name) { mutableStateOf(initial()) } as MutableState<T>
        resets[name] = { state.value = initial() }
        return state
    }

    fun write(name: String, failureMessage: (Throwable, String) -> String = ::friendlyWriteError): FormWriteState = writes.getOrPut(name) {
        FormWriteState(scope, failureMessage = failureMessage, isCurrent = { owner ->
            val repo = repository
            !retired && repo != null && owner.familyId == familyId && owner.epoch == generation &&
                repo.tokens.formEpoch.value == owner.epoch &&
                (repo.offlineScope()?.let { it.first == owner.userId && it.second == owner.familyId } ?: true)
        })
    }

    /** What the form shows now, by field name. */
    fun fields(): Map<String, Any?> = states.mapValues { (it.value as MutableState<*>).value }

    /** Opens this form on [fields] typed for someone else; one holding an attempt keeps its own. */
    fun adopt(fields: Map<String, Any?>) {
        if (!holdsAttempt()) fields.forEach { (name, value) -> states[name] = mutableStateOf(value) }
    }

    fun resetFields() { if (writes.values.none { it.editsLocked || it.busy }) resets.values.forEach { it() } }

    /** An attempt in flight or unresolved (frozen snapshot retained): what a person switch parks. */
    fun holdsAttempt(): Boolean = !retired && writes.values.any { it.busy || it.snapshot != null }

    /** This form's owner is no longer shown: each send still on the wire becomes UNKNOWN. */
    fun hideWrites() { writes.values.forEach { it.hide() } }

    // Invalidate publication before cancelling: an API which ignores cancellation must not
    // run an old composition's member→relationship continuation after owner teardown.
    fun clearForm() {
        if (retired) return
        retired = true
        writes.values.forEach { it.invalidate() }
        scope.cancel(); boundary?.cancel()
        resets.values.forEach { it() }
        writes.clear(); states.clear(); resets.clear(); repository = null; scopeOwner = null; familyId = ""; generation = null
        val release = onClear
        onClear = null
        release?.invoke()
    }
}

/** One field of a form: kept by the launcher's [memory] when it has one, else by this composition.
 * [key] restarts the field when what the form edits changes. */
@Composable
internal fun <T> rememberField(memory: CreateFormMemory?, name: String, key: Any? = null, initial: () -> T): MutableState<T> =
    remember(memory, key) { memory?.state(name, initial) ?: mutableStateOf(initial()) }

/**
 * The launcher's form for [owner] (typically the person shown). A switch of
 * person inside the same session and family PARKS the shown owner's form when it holds an
 * unresolved attempt — hidden, never erased — and returning to that owner restores the same form,
 * attempt and key. A form with no attempt (a plain draft) is erased at the switch, as before.
 * Leaving the launcher (not a configuration change), another login or another family erases every
 * form it held; the end of a login erases each form itself ([CreateFormMemory.bind]). An app lock
 * keeps them.
 * TWIN: iOS EpisodesScreen addSubmits / web useFormWrite parked owners.
 */
@Composable
internal fun rememberCreateFormMemory(repo: DossierMDRepository, familyId: String, owner: Any): CreateFormMemory {
    val generation = formEpoch(repo)
    // Only random, non-secret lookup ids enter saved-instance state: one per owner this launcher
    // has shown in this session and family. Which owner each id is for stays in memory.
    var ids by rememberSaveable(repo, familyId, generation) { mutableStateOf(listOf<String>()) }
    val store = viewModel<CreateFormMemoryStore>()
    // A navigation restore may restore the ids of forms erased on normal disposal (or of none, after
    // process death); those name nothing live and are dropped. A retired owner can never dispatch.
    val live = ids.mapNotNull { id -> store.peek(id)?.takeIf { !it.retired }?.let { id to it } }
    var memory = live.firstOrNull { (_, form) -> form.boundTo(repo, familyId, owner) }?.second
    if (memory == null) {
        val id = newCreateKey()
        memory = store.get(id)
        memory.bind(repo, familyId, owner)
        ids = live.map { it.first } + id
    }
    val context = LocalContext.current
    val activity = remember(context) {
        generateSequence(context) { (it as? ContextWrapper)?.baseContext }.filterIsInstance<Activity>().firstOrNull()
    }
    // Every form this launcher holds for this session and family, parked or shown.
    val held = remember(repo, familyId, generation) { mutableSetOf<CreateFormMemory>() }
    held += live.map { it.second }
    held += memory
    // Only a form holding an unresolved attempt is parked: a plain draft left behind for another
    // person starts afresh when that person is shown again, as before the ruling.
    val shown = memory
    SideEffect {
        live.forEach { (_, form) ->
            if (form === shown) return@forEach
            // Hidden: a send still on the wire becomes UNKNOWN (canonical in-flight rule).
            form.hideWrites()
            if (!form.holdsAttempt()) { form.clearForm(); held -= form }
        }
    }
    DisposableEffect(held) {
        onDispose { if (activity?.isChangingConfigurations != true) held.toList().forEach { it.clearForm() } }
    }
    return memory
}
