package com.dossiermd.operator

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.material3.Button
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import com.dossiermd.ui.design.DossierTextField
import com.dossiermd.ui.design.FormDialog
import com.dossiermd.ui.design.WriteError
import java.io.IOException
import java.security.Signature
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import retrofit2.HttpException

/** The phone's answer to [challenge], once the fingerprint releases [signature]. Null when cancelled. */
internal suspend fun answer(
    challenge: AdminChallengeOut,
    paired: PairedConsole,
    signature: Signature,
    password: String?,
    prompt: FingerprintPrompt,
    title: String,
    subtitle: String,
    io: CoroutineDispatcher,
): AdminFactorAnswerRequest? {
    val unsigned = PhoneCredential.unsignedAssertion(challenge.options, paired.origin)
    val released = prompt.release(signature, title, subtitle) ?: return null
    val signed = withContext(io) {
        released.update(unsigned.message)
        released.sign()
    }
    return AdminFactorAnswerRequest(
        challenge.challenge_id,
        unsigned.signed(paired.credentialId, signed),
        password.takeIf { challenge.password_required },
    )
}

/**
 * Confirms ONE privileged action with the fingerprint, and the password when the console asks for
 * it. The one-use receipt goes only to the change it was made for. TWIN: `useOperatorStepUp` in
 * admin/src/components/OperatorStepUp.tsx.
 */
class StepUp(
    private val api: ConsoleApi,
    private val paired: PairedConsole,
    private val keys: PhoneKeys,
    private val prompt: FingerprintPrompt,
    private val io: CoroutineDispatcher = Dispatchers.IO,
) {
    internal class Ask(val action: String, val error: String?, val password: CompletableDeferred<String?>)

    /** The password dialog on screen. */
    internal var ask by mutableStateOf<Ask?>(null)
        private set

    /** [mutate]'s answer, or null when the operator cancelled and nothing was sent. */
    suspend fun <T : Any> confirm(
        purpose: String,
        target: String,
        action: String,
        mutate: suspend (receipt: String) -> T,
    ): T? {
        var refused: String? = null
        while (true) {
            val challenge = api.stepUpOptions(AdminStepUpOptionsRequest(purpose, target))
            val password = if (challenge.password_required) askPassword(action, refused) ?: return null else null
            val signature = withContext(io) { keys.signature(paired.keyAlias) } ?: throw PhoneException(KEY_GONE)
            val answer = answer(challenge, paired, signature, password, prompt, "Confirm it's you", "To $action", io)
                ?: return null
            val receipt = try {
                api.stepUpComplete(answer).receipt
            } catch (e: HttpException) {
                if (refusalCode(e) != "current_password_invalid") throw e
                refused = errorMessage(e)
                continue
            }
            return try {
                mutate(receipt)
            } catch (e: HttpException) {
                throw if (refusalCode(e) == "operator_step_up_required") PhoneException(STEP_UP_AGAIN) else e
            } catch (e: IOException) {
                // Sent, and the answer lost: it may have been made.
                throw PhoneException(UNCONFIRMED)
            }
        }
    }

    private suspend fun askPassword(action: String, error: String?): String? {
        val asked = Ask(action, error, CompletableDeferred())
        ask = asked
        try {
            return asked.password.await()
        } finally {
            ask = null
        }
    }
}

internal const val UNCONFIRMED =
    "The connection was lost, so this change may have been made. Refresh this page before you try again."
internal const val STEP_UP_AGAIN = "That confirmation can't be used any more. Try again."

@Composable
internal fun StepUpDialog(stepUp: StepUp) {
    val ask = stepUp.ask ?: return
    var password by remember(ask) { mutableStateOf("") }
    val cancel = { ask.password.complete(null); Unit }
    FormDialog(
        onDismissRequest = cancel,
        title = { Text("Confirm it's you") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                Text("Enter your password to ${ask.action}. Your fingerprint comes next.")
                DossierTextField(
                    password, "Password", { password = it },
                    password = true, keyboardType = KeyboardType.Password,
                )
                WriteError(ask.error)
            }
        },
        confirmButton = {
            Button(onClick = { ask.password.complete(password) }, enabled = password.isNotEmpty()) { Text("Continue") }
        },
        dismissButton = { OutlinedButton(onClick = cancel) { Text("Cancel") } },
    )
}
