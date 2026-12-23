package com.dossiermd.operator

import android.os.SystemClock
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import java.io.IOException
import java.security.SecureRandom
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

sealed interface OperatorState {
    data object NotPaired : OperatorState

    /** Paired, and no session: the fingerprint opens one. */
    data class Locked(val paired: PairedConsole, val passwordNeeded: Boolean = false) : OperatorState

    class Open(val console: Console, val account: AdminAccountOut) : OperatorState
}

/** How long the app may be out of sight before its session ends. */
const val LOCK_AFTER_MS = 60_000L

const val KEY_GONE =
    "This phone's fingerprints changed, so its key was deleted. Remove the phone in the console, then pair it again."
private const val PAIRING_REFUSED =
    "The code, email or password isn't right, or the code has expired. You can make a new code in the console."
private const val PAIRING_UNKNOWN =
    "The connection was lost before the console answered. If the console lists this phone now, remove it there. Then pair again with a new code."
private const val PHONE_REFUSED =
    "The console didn't accept this phone. If it was removed there, unpair it here and pair it again."

/**
 * Pairing, unlocking and locking. A session exists only while the state is [OperatorState.Open] and
 * only in memory: locking drops it, and every unlock is a new sign-in with the fingerprint.
 */
class OperatorModel(
    private val store: PairedConsoleStore,
    private val keys: PhoneKeys,
    private val newConsole: (origin: String, onEnded: () -> Unit) -> Console = ::Console,
    private val now: () -> Long = SystemClock::elapsedRealtime,
    private val io: CoroutineDispatcher = Dispatchers.IO,
    /** Outlives this model, so a sign-out still reaches the console when the app closes. */
    private val farewell: CoroutineScope = CoroutineScope(SupervisorJob() + Dispatchers.IO),
) : ViewModel() {
    var state by mutableStateOf(rest())
        private set
    var busy by mutableStateOf(false)
        private set
    var message by mutableStateOf<String?>(null)
        private set

    /** Counts the locks, so a screen empties a typed password at each one. */
    var locks by mutableIntStateOf(0)
        private set

    private var work: Job? = null
    private var away: Job? = null
    private var leftAt: Long? = null

    private fun rest(): OperatorState = store.read()?.let { OperatorState.Locked(it) } ?: OperatorState.NotPaired

    /** Makes a key, registers it with the one-use [Pairing.code] and the password, then unlocks. */
    fun pair(pairing: Pairing, password: String, label: String, prompt: FingerprintPrompt) = work {
        val idBytes = ByteArray(32).also(SecureRandom()::nextBytes)
        val paired = PairedConsole(pairing.origin, pairing.email, PhoneCredential.base64Url(idBytes))
        val console = newConsole(paired.origin) {}
        var answered = true
        var kept = false
        try {
            console.begin()
            val challenge = console.api.pairOptions(
                AdminPhonePairOptionsRequest(pairing.email, password, pairing.code),
            )
            val key = withContext(io) { keys.create(paired.keyAlias) }
            answered = false
            console.api.pairComplete(
                AdminPasskeyCompleteRequest(
                    challenge.challenge_id,
                    PhoneCredential.registration(challenge.options, paired.origin, idBytes, key),
                    label,
                ),
            )
            store.write(paired)
            kept = true
        } catch (e: IOException) {
            throw if (answered) e else PhoneException(PAIRING_UNKNOWN)
        } catch (e: retrofit2.HttpException) {
            throw if (refusalCode(e) == "operator_factor_invalid") PhoneException(PAIRING_REFUSED) else e
        } finally {
            if (!kept) keys.delete(paired.keyAlias)
            farewell.launch { console.end() }
        }
        state = OperatorState.Locked(paired)
        open(paired, password = null, prompt)
    }

    /** Signs in with the fingerprint. [password] only when the lock screen asked for it. */
    fun unlock(password: String?, prompt: FingerprintPrompt) {
        val paired = (state as? OperatorState.Locked)?.paired ?: return
        work { open(paired, password, prompt) }
    }

    private suspend fun open(paired: PairedConsole, password: String?, prompt: FingerprintPrompt) {
        val signature = withContext(io) { keys.signature(paired.keyAlias) }
        if (signature == null) {
            forget(paired)
            message = KEY_GONE
            return
        }
        lateinit var console: Console
        console = newConsole(paired.origin) {
            viewModelScope.launch { if ((state as? OperatorState.Open)?.console === console) lock() }
        }
        var opened = false
        try {
            console.begin()
            val challenge = console.api.signinOptions(AdminPhoneSigninRequest(paired.credentialId))
            if (challenge.password_required && password == null) {
                state = OperatorState.Locked(paired, passwordNeeded = true)
                return
            }
            val unsigned = PhoneCredential.unsignedAssertion(challenge.options, paired.origin)
            val released = prompt.release(signature, "Unlock the console", consoleHost(paired.origin)) ?: return
            val signed = withContext(io) {
                released.update(unsigned.message)
                released.sign()
            }
            console.signIn(
                AdminFactorAnswerRequest(
                    challenge.challenge_id,
                    unsigned.signed(paired.credentialId, signed),
                    password.takeIf { challenge.password_required },
                ),
            )
            val account = console.api.me()
            // The lock may have come while the last answer was on its way.
            if (!viewModelScope.isActive || work?.isActive != true) return
            state = OperatorState.Open(console, account)
            opened = true
        } catch (e: retrofit2.HttpException) {
            throw if (refusalCode(e) == "operator_factor_invalid") PhoneException(PHONE_REFUSED) else e
        } finally {
            if (!opened) farewell.launch { console.end() }
        }
    }

    /** Ends the session here at once and on the server as soon as it can be reached. */
    fun lock() {
        work?.cancel()
        busy = false
        message = null
        locks++
        (state as? OperatorState.Open)?.let { open -> farewell.launch { open.console.end() } }
        state = rest()
    }

    /** Deletes the key. The console still lists the phone until the operator removes it there. */
    fun unpair() {
        val paired = store.read()
        lock()
        paired?.let(::forget)
    }

    private fun forget(paired: PairedConsole) {
        keys.delete(paired.keyAlias)
        store.clear()
        state = OperatorState.NotPaired
    }

    /** The app went out of sight. */
    fun left() {
        leftAt = now()
        away?.cancel()
        away = viewModelScope.launch {
            delay(LOCK_AFTER_MS)
            lock()
        }
    }

    /** The app is back. The timer may have slept with the phone, so the clock decides. */
    fun returned() {
        away?.cancel()
        val left = leftAt ?: return
        leftAt = null
        if (now() - left >= LOCK_AFTER_MS) lock()
    }

    override fun onCleared() = lock()

    private fun work(block: suspend () -> Unit) {
        if (busy) return
        busy = true
        message = null
        work = viewModelScope.launch {
            try {
                block()
            } catch (e: kotlinx.coroutines.CancellationException) {
                throw e
            } catch (e: Exception) {
                message = errorMessage(e)
            }
            busy = false
        }
    }
}
