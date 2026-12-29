package com.dossiermd.ui

import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Visibility
import androidx.compose.material.icons.outlined.VisibilityOff
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.FocusDirection
import androidx.compose.ui.focus.focusProperties
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.layout.onGloballyPositioned
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.*
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.DialogProperties
import com.dossiermd.data.*
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.Dialog
import com.dossiermd.ui.design.OutlinedButton
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.formDialogProperties
import com.dossiermd.ui.design.formDialogWidth
import com.dossiermd.ui.design.OutlinedTextField
import com.dossiermd.ui.design.WriteError
import com.google.gson.JsonParser
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.launch

// Twins: web/components/RecentAuthDialog.tsx ↔ iOS Screens/RecentAuthDialog.swift.
// [passkeyOffered]: false once the account is known to have no passkey.
// [ownerCode]: the emailed sign-in code lifts a wait after too many tries and never replaces the
// password, so with [ownerNeeded] it appears only when there is a wait, then stays until close.
// Keep credentials through admission refusals; completion/cancellation removes this unsaved dialog state.
@Composable
internal fun RecentAuthDialog(factorRequired:Boolean,busy:Boolean,error:String?,passwordEnabled:Boolean=true,passkeyEnabled:Boolean=true,onPassword:(String,String?)->Unit,onPasskey:(String?)->Unit,onCancel:()->Unit,ownerCode: @Composable () -> Unit = {},description:String=RECENT_AUTH_DESCRIPTION,ownerNeeded:Boolean=true,passkeyOffered:Boolean=true) {
    var ownerShown by remember{mutableStateOf(ownerNeeded)}
    if(ownerNeeded)ownerShown=true
    var password by rememberUntilLock { "" };var factor by rememberUntilLock { "" };var visible by remember{mutableStateOf(false)}
    val focus=remember{FocusRequester()};val passkeyFocus=remember{FocusRequester()}
    Dialog(onDismissRequest=onCancel,properties=formDialogProperties(DialogProperties())){
        var fieldAttached by remember{mutableStateOf(false)}
        var proofAttempt by remember{mutableIntStateOf(0)}
        // A frame resumes before layout; wait for the actual field, including re-enabling
        // the field after a refused proof. The canonical width avoids floating-label remeasurement.
        // A passkey-only account was asked for its passkey; the next step is that button.
        val passkeyNext=error==PASSKEY_REQUIRED && passkeyEnabled
        LaunchedEffect(busy,proofAttempt,fieldAttached,passkeyNext){if(!busy && fieldAttached){if(passkeyNext)passkeyFocus.requestFocus() else focus.requestFocus()}}
        Surface(shape=MaterialTheme.shapes.large,modifier=Modifier.width(formDialogWidth(LocalConfiguration.current.screenWidthDp.dp)).semantics{paneTitle=RECENT_AUTH_TITLE}){
            Column(Modifier.fillMaxWidth().verticalScroll(rememberScrollState()).padding(20.dp),verticalArrangement=Arrangement.spacedBy(12.dp)){
                Text(RECENT_AUTH_TITLE,style=MaterialTheme.typography.headlineSmall)
                Text(description)
                OutlinedTextField(password,{password=it},label={Text("Current password")},enabled=!busy,visualTransformation=if(visible)VisualTransformation.None else PasswordVisualTransformation(),trailingIcon={IconButton(onClick={visible=!visible},enabled=!busy){Icon(if(visible)Icons.Outlined.VisibilityOff else Icons.Outlined.Visibility,contentDescription=if(visible)"Hide password" else "Show password")}},modifier=Modifier.fillMaxWidth().focusRequester(focus).onGloballyPositioned{fieldAttached=true}.semantics{contentDescription="Current password"})
                if(factorRequired){Text(RECENT_AUTH_FACTOR);OutlinedTextField(factor,{factor=it},label={Text("Authenticator or recovery code")},enabled=!busy,modifier=Modifier.fillMaxWidth().semantics{contentDescription="Authenticator or recovery code"})}
                if(!error.isNullOrEmpty())WriteError(error)
                if(ownerShown)ownerCode()
                Button(onClick={proofAttempt++;onPassword(password,factor.ifBlank{null})},enabled=!busy && passwordEnabled && password.isNotEmpty() && (!factorRequired || factor.isNotEmpty()),modifier=Modifier.fillMaxWidth().semantics{contentDescription="Confirm"}){Text("Confirm")}
                if(passkeyOffered)OutlinedButton(onClick={proofAttempt++;onPasskey(factor.ifBlank{null})},enabled=!busy && passkeyEnabled && (!factorRequired || factor.isNotEmpty()),modifier=Modifier.fillMaxWidth().focusRequester(passkeyFocus).semantics{contentDescription="Use a passkey"}){Text("Use a passkey")}
                TextButton(onClick=onCancel,modifier=Modifier.fillMaxWidth().semantics{contentDescription="Cancel"}){Text("Cancel")}
            }
        }
    }
}
/** Keep a return request until its real trigger is attached and enabled.
 *  Twin: web RecentAuthDialog's disabled-attribute observer. */
@Composable
internal fun Modifier.recentAuthTrigger(state:RecentAuthState,trigger:FocusRequester,enabled:Boolean=true):Modifier {
    var attached by remember(trigger){mutableStateOf(false)}
    LaunchedEffect(state.focusReturn,state.pending,enabled,attached){
        if(state.focusReturn===trigger && state.pending==null && enabled && attached){
            if(trigger.requestFocus(FocusDirection.Enter))state.focusReturn=null
        }
    }
    // Compose buttons normally refuse input focus in Touch mode; these explicit return targets
    // must accept it after a touch-triggered download too, without making a disabled button focusable.
    return focusRequester(trigger).focusProperties{canFocus=enabled}.onGloballyPositioned{attached=true}
}
class RecentAuthState(private val repo:DossierMDRepository,private val purpose:String="bulk_egress",private val getOwner:()->RecentAuthOwner) {
    private val sharing get()=purpose=="sharing"
    var pending by mutableStateOf<CompletableDeferred<RecentAuthReceipt?>?>(null);private set
    var owner:RecentAuthOwner?=null;private set
    var busy by mutableStateOf(false)
    var factor by mutableStateOf(false)
    var passkeyOffered by mutableStateOf(true)
    var error by mutableStateOf<String?>(null)
    var announcement by mutableStateOf<String?>(null)
    private var returnFocus:FocusRequester?=null
    var focusReturn by mutableStateOf<FocusRequester?>(null)
    val retry=AuthRetryState()
    val signinCode=SigninCodeState(session = repo.tokens::sessionOwnerGeneration)
    val controller=RecentAuthController(getOwner,onRequired={error=if(sharing)RECENT_AUTH_SHARING_REQUIRED else RECENT_AUTH_REQUIRED}) { captured->
        check(pending==null){RECENT_AUTH_FAILED}
        val reply=CompletableDeferred<RecentAuthReceipt?>();pending=reply;owner=captured;busy=true
        try{
            try{val status=repo.api.twofaStatus();if(pending!==reply)throw RecentAuthCancelled();factor=status.enabled;passkeyOffered=status.has_passkey!=false}catch(e:retrofit2.HttpException){if(e.code() in listOf(404,405))throw IllegalStateException(RECENT_AUTH_FAILED);throw e}
            busy=false;reply.await()
        }
        finally{if(pending===reply){pending=null;owner=null;busy=false}}
    }
    suspend fun <T> run(action:RecentAuthAction,trigger:FocusRequester?=null,perform:suspend(String,RecentAuthAction,()->Boolean)->T):T {
        returnFocus=trigger;error=null;announcement=null
        return try{controller.run(action){token,captured,valid->perform(token,captured,valid)}}finally{focusReturn=trigger}
    }
    /** The ONE sharing helper: pass the receipt to the api call's `stepUpToken`. A declined prompt
     *  surfaces as a [LocalWriteRefusal]; the form that asked says so. */
    suspend fun <T> runSharing(deadlineMs:Long=com.dossiermd.data.offline.OfflinePolicy.FORM_WRITE_DEADLINE_MS,send:suspend(String?)->T):T {
        error=null
        return controller.runSharing(deadlineMs,send)
    }
    // A declined share says so in the form that asked; only a download has nowhere else to say it.
    fun cancel(){signinCode.clear();pending?.complete(null);pending=null;owner=null;retry.clear();busy=false;if(!sharing)announcement=RECENT_AUTH_ACTION_CANCELLED;focusReturn=returnFocus}
    fun dispose(){controller.ownerChanged();cancel();announcement=null}
    /** A mailed code lifts the wait for the password only: a passkey never spends it.
     *  TWIN: web useRecentAuth.tsx ↔ iOS UI/RecentAuth.swift. */
    fun allowed(method:String,now:Double=System.currentTimeMillis()/1_000.0)=!signinCode.busy && (method=="password" && signinCode.ready || retry.canRetry(method,now))
    suspend fun prove(method:String,password:String?,code:String?,passkeys:StepUpPasskeys){
        val reply=pending ?:return;val captured=owner ?:return
        if(busy || !allowed(method))return
        busy=true;error=null
        try{
            val body=if(method=="password")StepUpRequest(captured.family_id,current_password=password,totp_code=code,purpose=purpose) else {
                passkeys.requireSupported()
                val begin=repo.api.stepUpPasskeyBegin(StepUpPasskeyBeginRequest(captured.family_id,purpose))
                if(pending!==reply || getOwner()!=captured)return
                val json=passkeys.assertion(begin.options.toString())
                if(pending!==reply || getOwner()!=captured)return
                if(json==null){error=RECENT_AUTH_CANCELLED;return}
                StepUpRequest(captured.family_id,totp_code=code,passkey_handle=begin.handle,credential=JsonParser.parseString(json).asJsonObject,purpose=purpose)
            }
            if(pending!==reply || getOwner()!=captured)return
            val admission=if(method=="password")signinCode.takeProof() else null
            val proof=repo.api.stepUp(StepUpRequest(body.family_id,current_password=body.current_password,
                totp_code=body.totp_code,passkey_handle=body.passkey_handle,credential=body.credential,
                purpose=body.purpose,preauth_nonce=admission?.nonce,attempt_grant=admission?.grant))
            if(pending!==reply || getOwner()!=captured)return
            signinCode.clear();retry.clear();reply.complete(RecentAuthReceipt(proof.step_up_token,java.time.Instant.parse(proof.expires_at).toEpochMilli()/1000.0,captured));pending=null;owner=null
        }catch(e:Exception){
            if(pending!==reply)return
            if(e is retrofit2.HttpException && e.code() in listOf(404,405)){reply.completeExceptionally(IllegalStateException(RECENT_AUTH_UNAVAILABLE));pending=null;owner=null}
            else{retry.record(method,e);if(isPasskeyRequired(e))passkeyOffered=true;error=if(e is StepUpPasskeysUnavailable)RECENT_AUTH_PASSKEY_UNAVAILABLE else if(recentAuthRequired(e))RECENT_AUTH_REQUIRED else if(sharingAuthRequired(e))RECENT_AUTH_SHARING_REQUIRED else reauthFactorMessage(e) ?: RECENT_AUTH_FAILED}
        }finally{if(pending==null || pending===reply)busy=false}
    }
}
@Composable
internal fun rememberRecentAuth(repo:DossierMDRepository,familyId:String):RecentAuthState {
    val family=rememberUpdatedState(familyId);val context=LocalContext.current
    val state=remember(repo,familyId){RecentAuthState(repo){recentAuthOwner(repo,family.value)}}
    RecentAuthHost(repo,state,RECENT_AUTH_DESCRIPTION,remember(context){StepUpPasskeys.platform(context)})
    return state
}
/** The sharing prompt, hosted where the share was asked for (a Dialog over that form). The receipt
 *  it earns outlives this host: [SharingReceipts]. TWIN: web SharingAuthHost ↔ iOS sharingAuthHost. */
@Composable
internal fun rememberSharingAuth(repo:DossierMDRepository,familyId:String,passkeys:StepUpPasskeys?=null):RecentAuthState {
    val family=rememberUpdatedState(familyId);val context=LocalContext.current
    val state=remember(repo,familyId){RecentAuthState(repo,"sharing"){recentAuthOwner(repo,family.value)}}
    RecentAuthHost(repo,state,RECENT_AUTH_SHARING_DESCRIPTION,passkeys ?: remember(context){StepUpPasskeys.platform(context)})
    return state
}
@Composable
private fun RecentAuthHost(repo:DossierMDRepository,state:RecentAuthState,description:String,adapter:StepUpPasskeys) {
    val scope=rememberCoroutineScope();val now=authRetryNow()
    DisposableEffect(state){onDispose{state.dispose()}}
    // A proof belongs to the unlocked session that asked for it, so a prompt does not outlive a lock.
    val locked=LocalAppLocked.current
    LaunchedEffect(state,locked){if(locked && state.pending!=null)state.cancel()}
    state.announcement?.let{Text(it,modifier=Modifier.semantics{liveRegion=LiveRegionMode.Polite})}
    if(state.pending!=null)RecentAuthDialog(state.factor,state.busy,state.retry.message("password",now) ?:state.retry.message("passkey",now) ?:state.error,
        state.allowed("password",now),state.allowed("passkey",now),
        onPassword={password,code->scope.launch{state.prove("password",password,code,adapter)}},onPasskey={code->scope.launch{state.prove("passkey",null,code,adapter)}},onCancel=state::cancel,ownerCode={SigninCodeEntry(repo,state.signinCode,enabled=!state.busy,showFactor=false)},description=description,ownerNeeded=!state.signinCode.ready && !(state.retry.canRetry("password",now) && state.retry.canRetry("passkey",now)),passkeyOffered=state.passkeyOffered)
}
