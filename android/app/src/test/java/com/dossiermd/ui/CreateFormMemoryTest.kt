package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.StateRestorationTester
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.runtime.mutableStateOf
import com.dossiermd.data.*
import com.dossiermd.ui.theme.DossierMDTheme
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import java.util.concurrent.CopyOnWriteArrayList

/** Configuration recreation keeps PHI in ViewModel memory; the saved registry gets an opaque id. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class CreateFormMemoryTest {
    @get:Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    @Before fun setup() { api = FakeApi(); OfflineState.markOnline() }
    @After fun cleanup() { api.stop(); OfflineState.markOnline() }

    @Test fun configurationRetainsAttemptBytesAndAcknowledgeClosesTheRecreatedEditor() {
        val repo = api.repository()
        val restoration = StateRestorationTester(compose)
        val sent = CopyOnWriteArrayList<WriteSnapshot>()
        var memory: CreateFormMemory? = null
        var activity: android.app.Activity? = null
        restoration.setContent {
            val context = androidx.compose.ui.platform.LocalContext.current
            activity = generateSequence(context) { (it as? android.content.ContextWrapper)?.baseContext }
                .filterIsInstance<android.app.Activity>().firstOrNull()
            DossierMDTheme {
                val retained = rememberCreateFormMemory(repo, FAMILY_ID, "rotation-fixture")
                memory = retained
                val open = retained.state("open") { true }
                val write = retained.write("event")
                AddEventDialog(listOf(MemberDto("mem-1", "Maya")), "mem-1", {},
                    open = open.value, write = write, onRetry = write::retry,
                    onSave = { body ->
                        write.runKeyed(repo, FAMILY_ID, "mem-1", "events", body,
                            write = { frozen ->
                                sent.add(frozen)
                                if (sent.size == 1) throw java.io.IOException("lost")
                                EventOut("saved-1", "mem-1", event_type = "other", scheduled_for = "2026-10-16", status = "scheduled", title = "Fictional appointment")
                            }, onSuccess = { open.value = false })
                    })
            }
        }
        compose.onNodeWithText("Title", substring = false).performTextInput("Fictional appointment")
        compose.onNodeWithText("Save", substring = false).performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        val original = memory
        // The Android framework sets this flag before disposing an Activity for configuration.
        org.robolectric.util.ReflectionHelpers.setField(requireNotNull(activity), "mChangingConfigurations", true)
        restoration.emulateSavedInstanceStateRestore()
        org.robolectric.util.ReflectionHelpers.setField(requireNotNull(activity), "mChangingConfigurations", false)
        Assert.assertSame(original, memory)
        compose.onNodeWithText("Title", substring = false).assertIsNotEnabled().assertTextContains("Fictional appointment")
        compose.onNodeWithText("Retry", substring = false).performClick()
        compose.waitUntil(5_000) { compose.onAllNodesWithText("Add event").fetchSemanticsNodes().isEmpty() }
        Assert.assertEquals(2, sent.size)
        Assert.assertEquals(sent[0], sent[1])
    }

    @Test fun normalDisposalErasesTheOwnerAndDoesNotReviveADeadRegistryEntry() {
        val repo = api.repository()
        val restoration = StateRestorationTester(compose)
        lateinit var memory: CreateFormMemory
        restoration.setContent {
            val retained = rememberCreateFormMemory(repo, FAMILY_ID, "navigation-fixture")
            memory = retained
            androidx.compose.runtime.key(retained) {
                DossierMDTheme {
                    AddEventDialog(listOf(MemberDto("mem-1", "Maya")), "mem-1", {}, {}, write = retained.write("event"))
                }
            }
        }
        compose.onNodeWithText("Title", substring = false).performTextInput("Fictional old draft")
        val old = memory
        // No configuration flag: this is normal disposal followed by saved navigation state.
        restoration.emulateSavedInstanceStateRestore()
        compose.runOnIdle {
            Assert.assertTrue(old.retired)
            Assert.assertNotSame(old, memory)
            Assert.assertFalse(memory.retired)
        }
        compose.onNodeWithText("Title", substring = false).assertIsEnabled()
        compose.onNodeWithText("Fictional old draft", substring = false).assertDoesNotExist()
    }

    @Test fun repeatedNavigationDoesNotAccumulateRetiredViewModels() {
        val repo = api.repository()
        val restoration = StateRestorationTester(compose)
        lateinit var memory: CreateFormMemory
        lateinit var store: androidx.lifecycle.ViewModelStore
        restoration.setContent {
            store = requireNotNull(androidx.lifecycle.viewmodel.compose.LocalViewModelStoreOwner.current).viewModelStore
            memory = rememberCreateFormMemory(repo, FAMILY_ID, "navigation-fixture")
        }
        val keys = store.keys()
        repeat(20) {
            val old = memory
            restoration.emulateSavedInstanceStateRestore()
            compose.runOnIdle {
                Assert.assertTrue(old.retired)
                Assert.assertNotSame(old, memory)
                Assert.assertEquals(keys, store.keys())
            }
        }
    }

    @Test fun clearedFormsLeaveTheRegistryAndCannotBeRevivedByTheirSavedIds() {
        val store = CreateFormMemoryStore()
        val forms = org.robolectric.util.ReflectionHelpers.getField<Map<String, CreateFormMemory>>(store, "forms")
        repeat(20) { index ->
            val id = "form-$index"
            val memory = store.get(id)
            val draft = memory.state("phi") { "" }
            draft.value = "Fictional draft"
            Assert.assertSame(memory, store.get(id))
            memory.clearForm()
            Assert.assertEquals("", draft.value)
            Assert.assertTrue(forms.isEmpty())
            val replacement = store.get(id)
            Assert.assertNotSame(memory, replacement)
            memory.clearForm() // Late cleanup cannot remove the replacement.
            Assert.assertSame(replacement, store.get(id))
            replacement.clearForm()
            Assert.assertTrue(forms.isEmpty())
        }
    }

    @Test fun restoredOpaqueIdCannotAdoptAnotherPersonScope() {
        val repo = api.repository()
        val restoration = StateRestorationTester(compose)
        var owner = "person-a"
        var activity: android.app.Activity? = null
        lateinit var memory: CreateFormMemory
        restoration.setContent {
            val context = androidx.compose.ui.platform.LocalContext.current
            activity = generateSequence(context) { (it as? android.content.ContextWrapper)?.baseContext }
                .filterIsInstance<android.app.Activity>().firstOrNull()
            memory = rememberCreateFormMemory(repo, FAMILY_ID, owner)
        }
        val old = memory
        val note = old.state("phi") { "" }
        compose.runOnIdle { note.value = "Fictional person A note" }
        org.robolectric.util.ReflectionHelpers.setField(requireNotNull(activity), "mChangingConfigurations", true)
        owner = "person-b"
        try { restoration.emulateSavedInstanceStateRestore() }
        finally { org.robolectric.util.ReflectionHelpers.setField(requireNotNull(activity), "mChangingConfigurations", false) }
        compose.runOnIdle {
            Assert.assertTrue(old.retired)
            Assert.assertNotSame(old, memory)
            Assert.assertEquals("", note.value)
            Assert.assertEquals("", memory.state("phi") { "" }.value)
        }
    }

    /** viewModelScope work resumes on Robolectric's paused main looper, which waitUntil does not run. */
    private fun pumpMainLooper() = org.robolectric.Shadows.shadowOf(android.os.Looper.getMainLooper()).idle()

    /** Starts one keyed attempt on [form]'s "event" write whose answer is lost, and waits for UNKNOWN. */
    private fun loseOneAttempt(repo: DossierMDRepository, form: CreateFormMemory, subject: String, sent: MutableList<WriteSnapshot>) {
        compose.runOnIdle {
            val write = form.write("event")
            write.runKeyed(write.snapshotFor(repo, FAMILY_ID, subject, "events", mapOf("title" to "Fictional appointment")),
                write = { frozen -> sent.add(frozen); throw java.io.IOException("lost") }) {}
        }
        compose.waitUntil(5_000) { form.write("event").phase == WritePhase.UNKNOWN }
    }

    /**
     * Switching person KEEPS an unresolved create attempt — hidden while
     * another person is shown, restored with the SAME key on return. TWIN: web useFormWrite.test.tsx
     * "a person switch hides an unresolved attempt…" / iOS CreateSubmitParkingTests.
     */
    @Test fun aPersonSwitchHidesAndReturnRestoresTheSameAttempt() {
        val repo = api.repository()
        val owner = androidx.compose.runtime.mutableStateOf("person-a")
        val sent = CopyOnWriteArrayList<WriteSnapshot>()
        lateinit var memory: CreateFormMemory
        compose.renderScreen { memory = rememberCreateFormMemory(repo, FAMILY_ID, owner.value) }
        val first = compose.runOnIdle { memory }
        loseOneAttempt(repo, first, "person-a", sent)
        val original = first.write("event").snapshot
        compose.runOnIdle { owner.value = "person-b" }
        compose.runOnIdle {
            Assert.assertNotSame("another person never sees the attempt", first, memory)
            Assert.assertNull(memory.write("event").snapshot)
            Assert.assertFalse("hidden, not erased", first.retired)
        }
        compose.runOnIdle { owner.value = "person-a" }
        compose.runOnIdle {
            Assert.assertSame(first, memory)
            Assert.assertEquals(original, memory.write("event").snapshot)
            Assert.assertEquals(KEYED_WRITE_UNKNOWN, memory.write("event").error)
            Assert.assertTrue(memory.write("event").canRetry)
            memory.write("event").retry()
        }
        compose.waitUntil(5_000) { sent.size == 2 }
        Assert.assertEquals("Retry is the same key, owner and bytes", sent[0], sent[1])
    }

    /**
     * Canonical in-flight rule + per-begin generation: a send still on
     * the wire when its person is switched away becomes UNKNOWN, and its late answer settles
     * nothing, not even after the restored attempt's Retry has started; only the Retry's answer
     * does. TWIN: web useFormWrite.test.tsx "a hidden send's late answer…" / iOS
     * CreateSubmitStoreTests.testAHiddenSendsLateAnswerNeverSettlesTheRetry.
     */
    @Test fun aHiddenSendsLateAnswerNeverSettlesTheRetry() {
        val repo = api.repository()
        val owner = androidx.compose.runtime.mutableStateOf("person-a")
        val answers = CopyOnWriteArrayList<kotlinx.coroutines.CompletableDeferred<QuickLogOutcome>>()
        var acknowledged = 0
        lateinit var memory: CreateFormMemory
        compose.renderScreen { memory = rememberCreateFormMemory(repo, FAMILY_ID, owner.value) }
        val first = compose.runOnIdle { memory }
        compose.runOnIdle {
            val write = first.write("event")
            write.runKeyed(write.snapshotFor(repo, FAMILY_ID, "person-a", "events", mapOf("title" to "Fictional appointment")),
                write = { val answer = kotlinx.coroutines.CompletableDeferred<QuickLogOutcome>(); answers.add(answer); answer.await() }) { acknowledged++ }
        }
        compose.waitUntil(5_000) { pumpMainLooper(); answers.size == 1 }
        Assert.assertTrue(first.write("event").busy)
        compose.runOnIdle { owner.value = "person-b" }
        compose.runOnIdle {
            Assert.assertEquals("hidden in flight → UNKNOWN", WritePhase.UNKNOWN, first.write("event").phase)
            Assert.assertFalse(first.write("event").busy)
        }
        compose.runOnIdle { owner.value = "person-a" }
        compose.runOnIdle { Assert.assertSame(first, memory); memory.write("event").retry() }
        compose.waitUntil(5_000) { pumpMainLooper(); answers.size == 2 }
        compose.runOnIdle { answers[0].complete(QuickLogOutcome.SYNCED) }
        compose.waitForIdle()
        compose.runOnIdle {
            Assert.assertEquals("the hidden send's late answer settles nothing", 0, acknowledged)
            Assert.assertEquals(WritePhase.SUBMITTING, first.write("event").phase)
        }
        compose.runOnIdle { answers[1].complete(QuickLogOutcome.SYNCED) }
        compose.waitUntil(5_000) { pumpMainLooper(); acknowledged == 1 }
        compose.runOnIdle { Assert.assertEquals(WritePhase.CONFIRMED, first.write("event").phase) }
    }

    /** Only an unresolved attempt is parked: a plain draft left behind starts afresh, as before. */
    @Test fun aPersonSwitchStillErasesAPlainDraft() {
        val repo = api.repository()
        val owner = androidx.compose.runtime.mutableStateOf("person-a")
        lateinit var memory: CreateFormMemory
        compose.renderScreen { memory = rememberCreateFormMemory(repo, FAMILY_ID, owner.value) }
        val first = compose.runOnIdle { memory }
        val note = first.state("phi") { "" }
        compose.runOnIdle { note.value = "Fictional person A note" }
        compose.runOnIdle { owner.value = "person-b" }
        compose.runOnIdle { owner.value = "person-a" }
        compose.runOnIdle {
            Assert.assertTrue(first.retired)
            Assert.assertNotSame(first, memory)
            Assert.assertEquals("", memory.state("phi") { "" }.value)
        }
    }

    /** The session boundary (sign-out, lock, account/family change) still erases a hidden attempt. */
    @Test fun theEndOfTheLoginErasesAHiddenAttempt() {
        val repo = api.repository()
        val owner = androidx.compose.runtime.mutableStateOf("person-a")
        lateinit var memory: CreateFormMemory
        compose.renderScreen { memory = rememberCreateFormMemory(repo, FAMILY_ID, owner.value) }
        val first = compose.runOnIdle { memory }
        loseOneAttempt(repo, first, "person-a", CopyOnWriteArrayList())
        compose.runOnIdle { owner.value = "person-b" }
        compose.runOnIdle { repo.tokens.clearMemory() } // the app lock keeps it
        compose.runOnIdle { Assert.assertFalse(first.retired) }
        compose.runSessionIo { repo.tokens.save(TokenPair("next-login", "refresh")) }
        compose.waitUntil(5_000) { first.retired }
        compose.runOnIdle { Assert.assertNull(first.write("event").snapshot) }
    }

    /** rememberCreateFormWrite keys one attempt per scope key: a person switch parks it, return restores it. */
    @Test fun aKeyedCreateWriteIsParkedPerPerson() {
        val repo = api.repository()
        val person = androidx.compose.runtime.mutableStateOf("mem-1")
        val shown = androidx.compose.runtime.mutableStateOf(true)
        lateinit var write: FormWriteState
        compose.renderScreen { if (shown.value) write = rememberCreateFormWrite(repo, FAMILY_ID, "water/${person.value}") }
        val first = compose.runOnIdle { write }
        compose.runOnIdle {
            first.runKeyed(first.snapshotFor(repo, FAMILY_ID, "mem-1", "measurements", mapOf("value" to 250)),
                write = { throw java.io.IOException("lost") }) {}
        }
        compose.waitUntil(5_000) { first.phase == WritePhase.UNKNOWN }
        val original = first.snapshot
        compose.runOnIdle { person.value = "mem-2" }
        compose.runOnIdle { Assert.assertNotSame(first, write); Assert.assertNull(write.snapshot); Assert.assertEquals(original, first.snapshot) }
        compose.runOnIdle { person.value = "mem-1" }
        compose.runOnIdle { Assert.assertSame(first, write); Assert.assertEquals(original, write.snapshot) }
        // Leaving the launcher retires every attempt it held.
        compose.runOnIdle { shown.value = false }
        compose.runOnIdle { Assert.assertNull(first.snapshot) }
    }

    @Test fun ownerTeardownErasesMemoryAndRejectsFurtherDispatch() {
        val repo = api.repository()
        lateinit var memory: CreateFormMemory
        lateinit var write: FormWriteState
        compose.renderScreen {
            memory = rememberCreateFormMemory(repo, FAMILY_ID, "teardown-fixture")
            write = memory.write("event")
        }
        compose.runOnIdle {
            val value = memory.state("phi") { "" }
            value.value = "Fictional sensitive note"
            memory.clearForm()
            Assert.assertEquals("", value.value)
            Assert.assertNull(write.snapshot)
            write.runKeyed(WriteSnapshot(WriteOwner(null, "", FAMILY_ID, "mem-1", "events"), "{}", "new-key", System.currentTimeMillis()),
                write = { error("retired owner must never dispatch") }) {}
            Assert.assertNull(write.snapshot)
        }
    }

    @Test fun theEndOfTheLoginErasesConfigurationRetainedDrafts() {
        val repo = api.repository()
        lateinit var memory: CreateFormMemory
        compose.renderScreen { memory = rememberCreateFormMemory(repo, FAMILY_ID, "boundary-fixture") }
        val old = memory
        val value = old.state("phi") { "" }
        compose.runOnIdle { value.value = "Fictional sensitive note"; repo.tokens.clearMemory() }
        compose.runOnIdle { Assert.assertEquals("the app lock keeps it", "Fictional sensitive note", value.value) }
        compose.runSessionIo { repo.tokens.save(TokenPair("next-login", "refresh")) }
        compose.waitUntil(5_000) { old.retired }
        compose.runOnIdle { Assert.assertEquals("", value.value) }
    }

    /** Twin of the web BirthDateField.test.tsx and iOS BirthDateFieldTests. */
    @Test fun theExactBirthDateComesBackOnlyWhileItsYearStands() {
        val date = mutableStateOf("1975-04-12"); val year = mutableStateOf("1975"); val unknown = mutableStateOf(false)
        compose.renderScreen {
            BirthDateField(date.value, year.value, onChange = { d, y -> date.value = d; year.value = y },
                allowUnknown = true, unknown = unknown.value, onUnknownChange = { unknown.value = it })
        }
        fun pick(choice: String, d: String, y: String) {
            compose.onNodeWithText(choice).performClick()
            compose.runOnIdle { Assert.assertEquals(d to y, date.value to year.value) }
        }
        pick("Year only", "", "1975"); pick("Exact date", "1975-04-12", "1975")
        pick("Year only", "", "1975"); pick("Unknown", "", ""); pick("Exact date", "1975-04-12", "1975")
        pick("Year only", "", "1975")
        compose.runOnIdle { year.value = "1980" }
        pick("Exact date", "", "1980")
    }

    @Test fun frozenBirthDateDisablesBothPrecisionModesAndPickers() {
        compose.renderScreen { BirthDateField("", "1975", { _, _ -> error("locked field changed") }, enabled = false) }
        compose.onNodeWithText("Exact date").assertIsNotEnabled().tapEvenIfDisabled()
        compose.onNodeWithText("Year only").assertIsNotEnabled()
        compose.onNodeWithContentDescription("Year of birth picker").assertIsNotEnabled().tapEvenIfDisabled()
        compose.onNodeWithText("1974", substring = false).assertDoesNotExist()
    }
}
