package com.dossiermd.ui

import com.dossiermd.data.FamilyKeyChange
import com.dossiermd.data.PIN_MIN_DIGITS
import com.dossiermd.data.PIN_MIN_UNLOCK_DIGITS
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.ui.design.FormDialog
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.material3.IconButton
import androidx.compose.material.icons.outlined.VisibilityOff
import androidx.compose.material.icons.outlined.Visibility
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Fingerprint
import androidx.compose.material.icons.outlined.Lock
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.LocalContentColor
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.LocalTextStyle
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.autofill.ContentType
import androidx.compose.ui.draw.clip
import androidx.compose.ui.focus.FocusDirection
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.semantics.contentType
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.ModalBottomSheet
import com.dossiermd.ui.design.OutlinedButton
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.readableWhenDisabled
import com.dossiermd.ui.theme.SheetShape
import com.dossiermd.ui.theme.Space
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull

/** Explain known sign-in failures without inventing a remaining-attempt count or cooldown. */
internal fun authErrorMessage(error: String): String = when {
    Regex("^HTTP 401\\b").containsMatchIn(error) ->
        INVALID_SIGNIN
    Regex("^HTTP 429\\b").containsMatchIn(error) ->
        "Too many attempts. Try again in 1 minute."
    else -> error
}

@Composable
internal fun BiometricLockScreen(vm: MainViewModel) {
    val context = LocalContext.current
    val activity = remember(context) { context.findFragmentActivity() }
    var confirmPassword by remember { mutableStateOf(false) }
    // Auto-trigger the prompt once when the lock screen appears (keyed on the activity so it
    // fires once that's available; a cancel doesn't re-prompt — the user taps Unlock to retry).
    // The small delay lets the activity reach RESUMED so BiometricPrompt doesn't throw.
    LaunchedEffect(activity) {
        if (activity != null && !vm.unlocking) {
            kotlinx.coroutines.delay(250)
            if (!vm.unlocking) vm.unlock(activity)
        }
    }
    if (confirmPassword) {
        PasswordSignInConfirmation(vm, lockName = "biometric unlock") { confirmPassword = false }
    }
    Box(Modifier.fillMaxSize().background(MaterialTheme.colorScheme.background).imePadding().verticalScroll(rememberScrollState()), contentAlignment = Alignment.Center) {
        Column(
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.spacedBy(16.dp),
            modifier = Modifier.padding(32.dp),
        ) {
            // Fingerprint in a teal-tint circle (design).
            Box(
                modifier = Modifier
                    .size(72.dp)
                    .clip(androidx.compose.foundation.shape.CircleShape)
                    .background(MaterialTheme.colorScheme.secondaryContainer),
                contentAlignment = Alignment.Center,
            ) {
                Icon(
                    Icons.Outlined.Fingerprint,
                    contentDescription = null,
                    modifier = Modifier.size(34.dp),
                    tint = MaterialTheme.colorScheme.primary,
                )
            }
            Text(
                "DossierMD is locked",
                style = MaterialTheme.typography.titleLarge.copy(fontWeight = FontWeight.Bold),
                color = MaterialTheme.colorScheme.onBackground,
            )
            Text(
                "Unlock with your fingerprint or face to continue.",
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            vm.lockError?.let {
                Text(it, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodySmall)
            }
            // Without this the post-fingerprint session restore looked identical to "nothing
            // happened" — a static screen with a dead button.
            UnlockProgress(vm.unlocking)
            Button(
                onClick = { activity?.let { vm.unlock(it) } },
                enabled = activity != null && !vm.unlocking,
                shape = RoundedCornerShape(12.dp),
            ) { Text("Unlock") }
            TextButton(onClick = { confirmPassword = true }) { Text("Use password instead") }
        }
    }
}

/** What a sign-out would delete: the entries still queued on this device, counted, because
 *  "3 entries" is the only thing that tells a user what they are about to lose. Null (the
 *  argument) when the count itself could not be read — [rememberQueuedWriteCount] returns null
 *  rather than 0 when the queue's load threw, precisely so this can't say nothing would be lost
 *  when the truth is unknown — and the copy stays cautious rather than silent. Null (the
 *  RETURN) when there really are none. Every sign-out warning says it in these words — the lock
 *  screens' password confirm, Settings' sign-out confirm, and the change-email dialog (a change
 *  signs out).
 *  TWIN: ios/DossierMD/UI/SignOutCopy.swift `signOutConfirmCopy` (same strings for a known count;
 *  iOS has no unknown-count case yet, tracked as an issue). */
internal fun unsentEntriesWarning(queued: Int?): String? = when {
    queued == null -> "Some entries saved on this device may not have been sent yet. Signing out could delete them."
    queued <= 0 -> null
    queued == 1 -> "1 entry saved on this device has not been sent yet. Signing out deletes it."
    else -> "$queued entries saved on this device have not been sent yet. Signing out deletes them."
}

/** The same line when the sign-out holds the entries for this person's next sign-in instead
 *  ([MainViewModel.signOutUnreachable]). TWIN: iOS UI/SignOutCopy.swift `signOutKeptCopy`. */
internal fun unsentEntriesKept(queued: Int?): String? = when {
    queued == null -> "Some entries saved on this device may not have been sent yet. They stay here, encrypted, for when you sign in again."
    queued <= 0 -> null
    queued == 1 -> "1 entry saved on this device has not been sent yet. It stays here, encrypted, and is sent when you sign in again."
    else -> "$queued entries saved on this device have not been sent yet. They stay here, encrypted, and are sent when you sign in again."
}

/** Shown while the queue's first read is still out ([QueuedWriteCount.read] false): not a warning
 *  — nothing is known yet — and replaced by the counted copy the moment the read lands. */
internal const val SIGN_OUT_QUEUE_CHECKING = "Checking for entries not sent yet…"

/** The ONE place a sign-out dialog renders what it would delete: a family's new recovery phrase
 *  that nobody has saved yet, and what the queue holds: "checking" (muted) while the first
 *  read is out, else [unsentEntriesWarning] in the error colour, else nothing. Used by the lock
 *  screens' password confirm, [SignOutConfirmDialog], "Sign out everywhere" and the change-email
 *  dialog. */
@Composable
internal fun SignOutQueueNote(queued: QueuedWriteCount, style: TextStyle = LocalTextStyle.current, keepsEntries: Boolean = false) {
    if (FamilyKeyChange.pending != null) Text(KeyChangeCopy.SIGN_OUT, color = MaterialTheme.colorScheme.error, style = style)
    if (!queued.read) {
        Text(SIGN_OUT_QUEUE_CHECKING, color = MaterialTheme.colorScheme.onSurfaceVariant, style = style)
    } else if (keepsEntries) {
        unsentEntriesKept(queued.count.takeUnless { queued.cannotOpen })?.let { Text(it, style = style) }
    } else {
        // Unreadable entries are waiting, and a sign-out deletes them: its own line (TWIN: iOS).
        val warning = if (queued.cannotOpen) com.dossiermd.data.offline.QUEUE_CANNOT_OPEN_SIGN_OUT else unsentEntriesWarning(queued.count)
        warning?.let { Text(it, color = MaterialTheme.colorScheme.error, style = style) }
    }
}

/**
 * The ONE confirmation both lock screens show before "Use password instead".
 *
 * Signing out here is destructive in a way the wording has to carry: it clears the sealed
 * session, the encrypted offline vault AND any writes still queued on this device — and offline,
 * the user cannot sign back in at all. The PIN screen used to call [MainViewModel.signInWithPassword]
 * straight from the button, so one mis-tap beside "Unlock" deleted entries that had never been
 * sent.
 *
 * The queued entries are COUNTED in the copy, because "3 entries" is the only thing that tells a
 * user what they are about to lose.
 */
@Composable
private fun PasswordSignInConfirmation(vm: MainViewModel, lockName: String, onDismiss: () -> Unit) {
    val queue = remember(vm) { runCatching { vm.repo.offlineQueue() }.getOrNull() }
    val queued = rememberQueuedWriteCount(queue)
    FormDialog(
        onDismissRequest = onDismiss,
        title = { Text("Sign in with password?") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                Text(
                    "This turns off $lockName, signs you out, and deletes the offline " +
                        "copy on this device. Your data stays safe on the server — but you'll " +
                        "need a connection to sign back in.",
                )
                SignOutQueueNote(queued)
            }
        },
        confirmButton = {
            Button(onClick = { onDismiss(); vm.signInWithPassword() }, shape = RoundedCornerShape(12.dp)) {
                Text("Sign out")
            }
        },
        dismissButton = {
            TextButton(onClick = onDismiss) { Text("Cancel") }
        },
    )
}

/**
 * Confirmation for a deliberate sign-out that would destroy unsent offline entries.
 *
 * The counted copy already existed, on the lock screens, for exactly this hazard — but the button
 * users actually tap is the one in Settings' footer, and that one called `vm.logout()` directly:
 * no dialog, no count, no second tap. `logout()` reaches `wipeOfflineVault()`, and the write queue
 * lives under the vault by design ("a queued write is evidence of the entry it describes, so it's
 * encrypted exactly like the snapshot and wiped with it"), so three entries captured on a train
 * were deleted and nothing ever said so.
 *
 * Shown ONLY when something would be lost — with an empty queue the ordinary sign-out stays one
 * tap, which is why this returns the decision to the caller rather than always interposing.
 * [keepsEntries]: this sign-out holds them for the same person's next sign-in.
 */
@Composable
internal fun SignOutConfirmDialog(vm: MainViewModel, queued: QueuedWriteCount, onDismiss: () -> Unit,
    keepsEntries: Boolean = false, onConfirm: () -> Unit) {
    FormDialog(
        onDismissRequest = onDismiss,
        title = { Text("Sign out?") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                Text(
                    (if (keepsEntries) "" else "Signing out deletes the offline copy on this device. ") +
                        "Your data stays safe on the server — but you'll need a connection to sign back in.",
                )
                SignOutQueueNote(queued, keepsEntries = keepsEntries)
            }
        },
        confirmButton = {
            Button(onClick = { onDismiss(); onConfirm() }, shape = RoundedCornerShape(12.dp)) {
                Text("Sign out")
            }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } },
    )
}

/** PIN unlock (with duress). Deliberately shows NO hint that a duress PIN exists — a duress PIN
 *  just opens an empty/logged-out app. See data/PinLock.kt. */
@Composable
internal fun PinLockScreen(vm: MainViewModel) {
    var confirmPassword by remember { mutableStateOf(false) }
    var pin by remember { mutableStateOf("") }
    // The UNLOCK gate stays at four: raising it here would lock out every PIN set before the
    // setup minimum moved to PIN_MIN_DIGITS.
    val canSubmit = pin.length >= PIN_MIN_UNLOCK_DIGITS && !vm.unlocking
    val submit = {
        if (canSubmit) {
            vm.unlockWithPin(pin)
            pin = ""
        }
    }
    Box(Modifier.fillMaxSize().background(MaterialTheme.colorScheme.background).imePadding().verticalScroll(rememberScrollState()), contentAlignment = Alignment.Center) {
        Column(
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.spacedBy(16.dp),
            modifier = Modifier.padding(32.dp),
        ) {
            Box(
                modifier = Modifier
                    .size(72.dp)
                    .clip(androidx.compose.foundation.shape.CircleShape)
                    .background(MaterialTheme.colorScheme.secondaryContainer),
                contentAlignment = Alignment.Center,
            ) {
                Icon(
                    Icons.Outlined.Lock,
                    contentDescription = null,
                    modifier = Modifier.size(34.dp),
                    tint = MaterialTheme.colorScheme.primary,
                )
            }
            Text(
                "DossierMD is locked",
                style = MaterialTheme.typography.titleLarge.copy(fontWeight = FontWeight.Bold),
                color = MaterialTheme.colorScheme.onBackground,
            )
            Text(
                "Enter your PIN to continue.",
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            // No `contentType`: a password manager offering to fill or save the app-lock
            // PIN is not a convenience.
            com.dossiermd.ui.design.DossierTextField(
                value = pin,
                label = "PIN",
                onChange = { v -> pin = v.filter { it.isDigit() }.take(12) },
                password = true,
                keyboardType = KeyboardType.NumberPassword,
                imeAction = ImeAction.Done,
                keyboardActions = KeyboardActions(onDone = { submit() }),
            )
            vm.pinError?.let {
                Text(it, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodySmall)
            }
            UnlockProgress(vm.unlocking)
            Button(onClick = submit, enabled = canSubmit, shape = RoundedCornerShape(12.dp)) { Text("Unlock") }
            TextButton(onClick = { confirmPassword = true }) { Text("Use password instead") }
        }
    }
    if (confirmPassword) {
        PasswordSignInConfirmation(vm, lockName = "the PIN lock") { confirmPassword = false }
    }
}

/** The one "working on it" affordance both lock screens use while the session is being restored.
 *  Bounded by [com.dossiermd.data.offline.OfflinePolicy.SESSION_DEADLINE_MS], after which the app
 *  opens from the offline vault — so this is a short wait, never the old open-ended freeze. */
@Composable
private fun UnlockProgress(unlocking: Boolean) {
    if (!unlocking) return
    Row(
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        CircularProgressIndicator(modifier = Modifier.size(18.dp), strokeWidth = 2.dp)
        Text(
            "Connecting…",
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
    }
}

/** "Verify server security keys", for the signed-out screens that ask a server to prove itself. */
@Composable
internal fun ServerPinPrompt(vm: MainViewModel) {
    vm.pendingServerPinCheck?.let { pinCheck ->
        FormDialog(
            onDismissRequest = vm::dismissPendingServerPin,
            title = { Text(ServerKeyPromptCopy.TITLE) },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    // TWIN: web providers/AuthProvider.tsx (dialog description + SERVER_KEY_COMPARE_COPY)
                    // and iOS MainViewModel.serverKeyPromptMessage: same words, pinned by the
                    // `server_key_prompt` block of tests/fixtures/outward_sharing_v1.json.
                    Text(
                        ServerKeyPromptCopy.body(pinCheck.reason, pinCheck.origin),
                        style = MaterialTheme.typography.bodyMedium,
                    )
                    Text(
                        "Ask the person who runs the server for its security key fingerprint. If you run it yourself, its server-fingerprint command prints it. It must match the one below exactly. If it doesn't, or you can't check it, choose Cancel.",
                        style = MaterialTheme.typography.bodyMedium,
                    )
                    Text(
                        pinCheck.fingerprint,
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.primary,
                    )
                    Text(
                        "DossierMD will remember these keys for this server and block access if they ever change unexpectedly.",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            },
            confirmButton = { TextButton(onClick = vm::confirmPendingServerPin) { Text("Trust and continue") } },
            dismissButton = { TextButton(onClick = vm::dismissPendingServerPin) { Text("Cancel") } },
        )
    }
}

@Composable
internal fun LoginScreen(
    vm: MainViewModel,
    onOpenRecovery: ((String) -> Unit)? = null,
    passkeys: com.dossiermd.data.StepUpPasskeys =
        androidx.compose.ui.platform.LocalContext.current.let { context -> remember(context) { com.dossiermd.data.StepUpPasskeys.platform(context) } },
) = SignInCover { SignedOutFlow(vm, onOpenRecovery, passkeys) }

@Composable
private fun SignedOutFlow(vm: MainViewModel, onOpenRecovery: ((String) -> Unit)?, passkeys: com.dossiermd.data.StepUpPasskeys) {
    val owner = vm.signinCode
    val resetOwner = rememberSigninCodeState(vm.repo, "reset")
    androidx.compose.runtime.DisposableEffect(owner) { onDispose { owner.clear() } }
    var email by remember { mutableStateOf("") }
    var password by remember { mutableStateOf("") }
    var showSecretKey by remember { mutableStateOf(false) }
    var secretKey by remember { mutableStateOf("") }
    var step by remember { mutableStateOf(SignInStep.FORM) }
    // The 72-hour recovery (ui/RecoveryEscrowScreen.kt): its screen, and the sign-in notice, which
    // re-reads the device record on each revision.
    val recoveryDevice = com.dossiermd.security.RecoveryEscrowDevice.of(androidx.compose.ui.platform.LocalContext.current)
    var recoveryScreenOpen by remember { mutableStateOf(false) }
    var recoveryRevision by remember { mutableStateOf(0) }
    resetOwner.bind(email, "reset")
    owner.bind(email, "primary")
    ServerPinPrompt(vm)
    if (vm.signupOpen) {
        SignUpScreen(vm, onClose = vm::closeSignup)
        return
    }
    if (recoveryScreenOpen) {
        RecoveryEscrowScreen(vm, recoveryDevice, onBack = { recoveryScreenOpen = false; recoveryRevision++ })
        return
    }
    if (vm.twofaChallenge != null || vm.passkeyChallenge != null) {
        SecondFactorStep(vm, passkeys)
        return
    }
    // An accepted code only lifts the wait: the form asks for the password next.
    LaunchedEffect(owner.ready, step) { if (owner.ready && step == SignInStep.EMAIL_CODE) step = SignInStep.FORM }
    val toForm = { step = SignInStep.FORM }
    when (step) {
        SignInStep.FORM -> SignInForm(
            vm, owner, email, { email = it }, password, { password = it },
            secretKey = secretKey.takeIf { showSecretKey }, onSecretKey = { secretKey = it },
            onOpen = { step = it },
        ) {
            RecoveryWaitingNotice(recoveryDevice, recoveryRevision, onContinue = { recoveryScreenOpen = true })
        }
        SignInStep.OTHER_WAYS -> OtherWaysStep(toForm, onSecretKey = { showSecretKey = true; toForm() }, onOpen = { step = it })
        SignInStep.EMAIL_CODE -> EmailCodeStep(vm, owner, email, { email = it }, onBack = { owner.clear(); toForm() })
        SignInStep.PHRASE -> PhraseStep(vm, onOpenRecovery, toForm)
        SignInStep.FORGOT -> ForgotPasswordStep(vm, resetOwner, email, { email = it }, onPasteLink = { step = SignInStep.RESET_LINK }, onBack = toForm)
        SignInStep.RESET_LINK -> ResetLinkStep(vm, onBack = { step = SignInStep.FORGOT })
        SignInStep.SERVER -> ServerStep(vm, toForm)
    }
}

/** The sign-in form: everything on it fits one phone screen. The rest is one tap away. */
@Composable
private fun SignInForm(
    vm: MainViewModel,
    owner: SigninCodeState,
    email: String,
    onEmail: (String) -> Unit,
    password: String,
    onPassword: (String) -> Unit,
    /** Null while the Secret Key field is not shown. */
    secretKey: String?,
    onSecretKey: (String) -> Unit,
    onOpen: (SignInStep) -> Unit,
    notice: @Composable () -> Unit,
) {
    val retries = vm.authRetries
    val retryNow = authRetryNow()
    val focusManager = LocalFocusManager.current
    var showPassword by remember { mutableStateOf(false) }
    var missing by remember { mutableStateOf(false) }
    val waiting = !(owner.ready || retries.canRetry("password", retryNow))
    val signIn = {
        missing = email.isBlank() || password.isBlank()
        if (!missing && !vm.loggingIn && !waiting) vm.login(email, password, secretKey = secretKey.orEmpty())
    }
    // imePadding + scroll so the user can scroll from email to password with the keyboard up (the
    // content area shrinks above the keyboard instead of being hidden).
    BoxWithConstraints(Modifier.fillMaxSize().imePadding()) {
        Column(
            Modifier.fillMaxWidth().verticalScroll(rememberScrollState())
                // The height left between the system bars, so the server line sits at the bottom of
                // what the person can see.
                .heightIn(min = maxHeight).padding(start = 24.dp, end = 24.dp, top = 20.dp, bottom = 8.dp),
            verticalArrangement = Arrangement.spacedBy(16.dp),
        ) {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                // Decorative: the "DossierMD" beside it names it, so TalkBack hears the name once.
                BrandMark(height = 40.dp, boxed = true)
                Text("DossierMD", style = MaterialTheme.typography.titleLarge.copy(fontSize = 21.sp))
            }
            Text(
                buildAnnotatedString {
                    append("Your health.\n")
                    withStyle(SpanStyle(color = Cover.sand)) { append("In one record.") }
                },
                style = MaterialTheme.typography.displayLarge.copy(fontSize = 48.sp, lineHeight = 52.sp, letterSpacing = (-1).sp),
                modifier = Modifier.padding(top = 20.dp, bottom = 12.dp).semantics { heading() },
            )
            // Testers can never mistake the environment. Renders nothing on production.
            com.dossiermd.data.environmentBadge(vm.apiEnv)?.let { EnvironmentBadge(it) }
            LoginField(
                "Email", email, { missing = false; onEmail(it) }, KeyboardType.Email,
                contentType = ContentType.Username,
                imeAction = ImeAction.Next,
                keyboardActions = KeyboardActions(onNext = { focusManager.moveFocus(FocusDirection.Down) }),
            )
            // Large text has no room for both on the label's line: the link goes under the field.
            val largeText = LocalDensity.current.fontScale >= 1.5f
            val forgot: @Composable (Modifier) -> Unit = { modifier ->
                TextButton(enabled = !vm.loggingIn, onClick = { onOpen(SignInStep.FORGOT) }, contentPadding = PaddingValues(0.dp), modifier = modifier) {
                    Text(if (vm.loginError?.let(::authErrorMessage) == INVALID_SIGNIN || waiting) "Reset password" else "Forgot password?")
                }
            }
            Box {
                LoginField(
                    "Password", password, { missing = false; onPassword(it) }, KeyboardType.Password, password = !showPassword,
                    contentType = ContentType.Password,
                    imeAction = if (secretKey != null) ImeAction.Next else ImeAction.Done,
                    keyboardActions = KeyboardActions(onNext = { focusManager.moveFocus(FocusDirection.Down) }, onDone = { signIn() }),
                    trailing = {
                        IconButton(onClick = { showPassword = !showPassword }) {
                            Icon(
                                if (showPassword) Icons.Outlined.VisibilityOff else Icons.Outlined.Visibility,
                                contentDescription = if (showPassword) "Hide password" else "Show password",
                                tint = MaterialTheme.colorScheme.onSurfaceVariant,
                                modifier = Modifier.size(20.dp),
                            )
                        }
                    },
                )
                // Centred on the label's line, its touch area reaching into the gap above.
                if (!largeText) forgot(Modifier.align(Alignment.TopEnd).offset { IntOffset(0, (9.sp.toPx() - 24.dp.toPx()).toInt()) })
            }
            if (largeText) forgot(Modifier)
            if (secretKey != null) {
                LoginField(
                    SECRET_KEY_FIELD_LABEL, secretKey, onSecretKey, KeyboardType.Password, password = true,
                    imeAction = ImeAction.Done, keyboardActions = KeyboardActions(onDone = { signIn() }),
                )
            }
            if (missing) FormActionMessage(error = "Enter your email and password.")
            vm.loginError?.let {
                FormActionMessage(error = retries.errorMessage(authErrorMessage(it), retryNow, "password", "owner-password").takeIf { message -> message.isNotBlank() })
            }
            SigninCodeMessage(owner, retryNow)
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Button(
                    onClick = signIn,
                    enabled = !vm.loggingIn && !owner.busy && !waiting,
                    modifier = Modifier.fillMaxWidth().heightIn(min = 56.dp),
                    shape = RoundedCornerShape(12.dp),
                    colors = authButtonColors(),
                ) {
                    if (vm.loggingIn) {
                        CircularProgressIndicator(
                            modifier = Modifier.size(18.dp),
                            color = LocalContentColor.current,
                            strokeWidth = 2.dp,
                        )
                    } else {
                        Text(retries.label("password", "Sign in", retryNow), style = MaterialTheme.typography.titleMedium)
                    }
                }
                // A sign-in in flight disables every other way off this form; on a network that is not
                // answering, Cancel is the one that gives it back without waiting out the deadline.
                if (vm.loggingIn) {
                    TextButton(onClick = vm::cancelSignIn, modifier = Modifier.fillMaxWidth()) { Text("Cancel") }
                } else {
                    // The emailed code is what gets past a wait, so it is offered right there.
                    if (waiting) TextButton(onClick = { onOpen(SignInStep.EMAIL_CODE) }, modifier = Modifier.fillMaxWidth()) { Text(GET_SIGNIN_CODE) }
                    OutlinedButton(
                        onClick = vm::openSignup,
                        modifier = Modifier.fillMaxWidth().heightIn(min = 56.dp),
                        shape = RoundedCornerShape(12.dp),
                        border = BorderStroke(1.dp, MaterialTheme.colorScheme.outline),
                        colors = ButtonDefaults.outlinedButtonColors(contentColor = MaterialTheme.colorScheme.onBackground).readableWhenDisabled(),
                    ) { Text("Create account", style = MaterialTheme.typography.titleMedium) }
                    TextButton(onClick = { onOpen(SignInStep.OTHER_WAYS) }, modifier = Modifier.fillMaxWidth()) { Text(OTHER_WAYS_TO_SIGN_IN) }
                }
            }
            notice()
            androidx.compose.foundation.layout.Spacer(Modifier.weight(1f))
            ServerLine(vm, onClick = { onOpen(SignInStep.SERVER) })
        }
    }
}

/** The step after a correct password on an account with a second factor. */
@Composable
private fun SecondFactorStep(vm: MainViewModel, passkeys: com.dossiermd.data.StepUpPasskeys) {
    val retries = vm.authRetries
    val challenge = vm.passkeyChallenge
    // Passkey step: a correct password on an account whose only factor is a passkey.
    // TWIN: web PasskeyFactorStep.tsx ↔ iOS App/AppRoot.swift LoginScreen.
    val byPasskey = vm.twofaChallenge == null && challenge != null
    var code by remember(vm.twofaChallenge) { mutableStateOf("") }
    if (byPasskey) LaunchedEffect(challenge) { vm.completePasskeyFactor(passkeys) }
    AuthStep(
        "Confirm it's you",
        onBack = vm::cancelTwofa,
        systemBack = leaveApp(),
        intro = if (byPasskey) "Confirm it's you with your passkey to finish signing in."
        else "Enter the 6-digit code from your authenticator app (or a recovery code).",
    ) {
        // Read where it is drawn: a clock read outside this block can lag a new wait by a tick.
        val retryNow = authRetryNow()
        if (!byPasskey) com.dossiermd.ui.design.DossierTextField(value = code, label = "Authentication code", onChange = { code = it })
        vm.loginError?.let { AuthRetryNotice(retries, vm.factorRetryAction, authErrorMessage(it), retryNow) }
        AuthButton(
            if (vm.loggingIn) "Verifying…" else retries.label(vm.factorRetryAction, if (byPasskey) "Use a passkey" else "Verify", retryNow),
            enabled = !vm.loggingIn && (byPasskey || code.isNotBlank()) && retries.canRetry(vm.factorRetryAction, retryNow),
        ) { if (byPasskey) vm.completePasskeyFactor(passkeys) else vm.verifyTwofa(code) }
    }
}

/** Existing web recovery route, derived only from the selected fixed environment.
 *  TWIN: iOS Data/Environments.swift `ApiEnvironment.recoveryUrl`. */
internal fun loginRecoveryUrl(env: com.dossiermd.data.ApiEnv): String {
    val base = java.net.URI(env.baseUrl)
    require(base.scheme == "https" || (com.dossiermd.BuildConfig.DEBUG && base.scheme == "http"))
    return java.net.URI(base.scheme, null, base.host, base.port, "/recover", null, null).toASCIIString()
}

@Composable
private fun LoginField(
    label: String,
    value: String,
    onChange: (String) -> Unit,
    type: KeyboardType,
    password: Boolean = false,
    contentType: ContentType? = null,
    imeAction: ImeAction = ImeAction.Default,
    keyboardActions: KeyboardActions = KeyboardActions.Default,
    trailing: (@Composable () -> Unit)? = null,
) {
    // Without a declared contentType a password manager can neither fill this field nor offer to
    // save what was typed into it — no email/password field in the app had one. The look
    // itself is `design/TextField.kt`'s `DossierTextField` — this is where it started.
    com.dossiermd.ui.design.DossierTextField(
        value = value,
        label = label,
        onChange = onChange,
        password = password,
        keyboardType = type,
        contentType = contentType,
        imeAction = imeAction,
        keyboardActions = keyboardActions,
        trailing = trailing,
    )
}

/** Set-up dialog for the PIN lock (+ optional duress PIN). Numeric fields, all validated locally
 *  before [onConfirm]; the actual sealing happens in [MainViewModel.enablePinLock]. */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun PinSetupDialog(onDismiss: () -> Unit, onConfirm: (String, String?) -> Unit) {
    var pin by rememberUntilLock { "" }
    var confirm by rememberUntilLock { "" }
    var duress by rememberUntilLock { "" }
    var error by remember { mutableStateOf<String?>(null) }
    fun digits(v: String) = v.filter { it.isDigit() }.take(12)
    fun validate(): String? = when {
        pin.length < PIN_MIN_DIGITS -> "Use at least $PIN_MIN_DIGITS digits."
        pin != confirm -> "PINs don't match."
        duress.isNotEmpty() && duress == pin -> "The duress PIN must differ from your PIN."
        duress.isNotEmpty() && duress.length < PIN_MIN_DIGITS ->
            "The duress PIN needs at least $PIN_MIN_DIGITS digits."
        else -> null
    }
    // Live once both PIN fields are non-empty: a mismatch or a too-short/duplicate duress
    // PIN used to surface only on submit, forcing a full retype of both fields.
    LaunchedEffect(pin, confirm, duress) {
        if (pin.isNotEmpty() && confirm.isNotEmpty()) error = validate()
    }
    fun submit() {
        val result = validate()
        error = result
        if (result == null) onConfirm(pin, duress.ifEmpty { null })
    }
    val largeText = LocalDensity.current.fontScale >= 1.6f
    ModalBottomSheet(
        onDismissRequest = onDismiss,
        sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true),
        shape = SheetShape,
        containerColor = MaterialTheme.colorScheme.surface,
    ) {
        Column(
            Modifier.fillMaxWidth()
                .heightIn(max = LocalConfiguration.current.screenHeightDp.dp * 0.9f)
                .imePadding()
                .padding(start = Space.gutter, end = Space.gutter, bottom = Space.gutter),
            verticalArrangement = Arrangement.spacedBy(Space.cardGap),
        ) {
            Text("Set a PIN", style = MaterialTheme.typography.headlineSmall)
            Column(
                Modifier.weight(1f, fill = false).verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                MutedText(
                    "Opens DossierMD without biometric hardware. The two locks are mutually " +
                        "exclusive. Use at least $PIN_MIN_DIGITS digits — a shorter PIN can be " +
                        "guessed by someone holding your phone.",
                )
                PinField("PIN", pin) { pin = digits(it) }
                PinField("Confirm PIN", confirm) { confirm = digits(it) }
                // A divider — not just a label — so this reads as its own skippable step rather
                // than part of confirming the PIN above it.
                HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                PinField("Duress PIN (optional)", duress, placeholder = "Leave blank to skip") { duress = digits(it) }
                MutedText(
                    "Entering it opens an empty, logged-out app instead of yours. It must " +
                        "differ from your real PIN.",
                )
                MutedText(
                    "Home screen widgets keep showing your last values while DossierMD is locked, and " +
                        "go blank when you enter the duress PIN. Someone watching could tell that the " +
                        "empty app is a decoy. To avoid that, remove the DossierMD widgets.",
                )
                MutedText(
                    "A filler blob is stored either way, so what's on disk never reveals whether " +
                        "a duress PIN is armed.",
                )
                error?.let {
                    Text(it, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodySmall)
                }
                Spacer(Modifier.height(4.dp))
            }
            HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
            if (largeText) {
                Column(
                    Modifier.fillMaxWidth(),
                    verticalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Button(onClick = ::submit, shape = RoundedCornerShape(12.dp), modifier = Modifier.fillMaxWidth()) {
                        Text("Turn on PIN lock")
                    }
                    OutlinedButton(onClick = onDismiss, shape = RoundedCornerShape(12.dp), modifier = Modifier.fillMaxWidth()) {
                        Text("Cancel")
                    }
                }
            } else {
                Row(
                    Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Button(onClick = ::submit, shape = RoundedCornerShape(12.dp), modifier = Modifier.weight(1f)) {
                        Text("Turn on PIN lock")
                    }
                    OutlinedButton(onClick = onDismiss, shape = RoundedCornerShape(12.dp)) { Text("Cancel") }
                }
            }
        }
    }
}

@Composable
private fun PinField(label: String, value: String, placeholder: String? = null, onChange: (String) -> Unit) {
    // No `contentType` here, deliberately: a password manager offering to save or fill a
    // PIN — let alone the duress PIN — is not a convenience.
    com.dossiermd.ui.design.DossierTextField(
        value = value,
        label = label,
        onChange = onChange,
        password = true,
        placeholder = placeholder,
        keyboardType = KeyboardType.NumberPassword,
    )
}
