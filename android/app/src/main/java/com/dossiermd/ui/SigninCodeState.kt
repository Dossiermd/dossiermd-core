package com.dossiermd.ui

import androidx.compose.runtime.*
import com.dossiermd.data.AttemptGrantOut
import kotlinx.coroutines.CancellationException
import java.security.SecureRandom
import java.util.Base64

// TWIN: web/src/lib/useOwnerAdmission.ts ↔ ios/DossierMD/UI/SigninLinkState.swift.
// Ceremony memory only: never saved state, DataStore, vault, queue, or a repository default.
class SigninAttemptProof(val nonce: String, val grant: String) {
    override fun toString() = "SigninAttemptProof(redacted)"
}

class SigninCodeState(
    private val session: () -> Long = { 0L },
    private val clock: () -> Double = { System.currentTimeMillis() / 1_000.0 },
    private val login: () -> Long = session,
) {
    private var boundary = session()
    private var binding: Pair<String, String>? = null
    private var generation = 0L
    private var grant: String? by mutableStateOf(null)
    private var expires = 0.0
    var nonce = newNonce(); private set
    var busy by mutableStateOf(false); private set
    var code by mutableStateOf("")
    var factor by mutableStateOf("")
    var entryOpen by mutableStateOf(false)
    var message by mutableStateOf<String?>(null)
    var messageAction by mutableStateOf<String?>(null)
    val retries = AuthRetryState(clock)
    val ready: Boolean get() = session() == boundary && grant != null && expires > clock()

    fun bind(email: String, stage: String) {
        val next = email.trim().lowercase(java.util.Locale.ROOT) to stage
        if (binding != next || boundary != session()) { clear(); binding = next }
    }
    fun begin(): Long? {
        if (boundary != session()) clear()
        if (busy) return null
        busy = true
        return ++generation
    }
    fun current(ticket: Long): Boolean = ticket == generation && session() == boundary
    fun finish(ticket: Long): Boolean {
        if (!busy || !current(ticket)) return false
        busy = false
        return true
    }
    fun accept(ticket: Long, response: AttemptGrantOut): Boolean {
        if (!finish(ticket)) return false
        grant = response.attempt_grant
        expires = clock() + response.expires_in
        code = ""; entryOpen = false
        messageAction = null
        message = "Sign-in code accepted. Enter your password to continue."
        return true
    }
    fun takeProof(): SigninAttemptProof? {
        val proof = if (ready) SigninAttemptProof(nonce, grant!!) else null
        grant = null; expires = 0.0
        message = null; messageAction = null
        return proof
    }
    fun clear() {
        generation++; boundary = session(); busy = false
        grant = null; expires = 0.0; nonce = newNonce()
        code = ""; factor = ""; entryOpen = false; message = null; messageAction = null; retries.clear()
    }
    /** Explicit one-use proof, fenced before publication even for non-cancellable mutations. An app
     *  lock during the send retires the code, not the answer: the change may have happened, and the
     *  answer may hold the only copy of a new recovery phrase. */
    suspend fun <T> attempt(block: suspend (SigninAttemptProof?) -> T): T {
        val ticket = begin() ?: throw CancellationException("Credential action in progress")
        val sentSession = boundary
        val sentLogin = login()
        fun sameLogin() = session() != sentSession && login() == sentLogin
        val proof = takeProof()
        try {
            val result = block(proof)
            if (finish(ticket)) clear()
            else if (!sameLogin()) throw CancellationException("Credential action retired")
            return result
        } catch (failure: Exception) {
            if (!current(ticket) && !sameLogin()) throw CancellationException("Credential action retired")
            throw failure
        } finally {
            if (current(ticket) && proof != null) factor = ""
            finish(ticket)
        }
    }
    private fun newNonce(): String = Base64.getUrlEncoder().withoutPadding()
        .encodeToString(ByteArray(32).also { SecureRandom().nextBytes(it) })
}
