package com.dossiermd.ui

import com.dossiermd.data.*
import com.google.gson.JsonParser
import retrofit2.HttpException
// Twins: web/src/lib/recentAuth.ts ↔ ios/DossierMD/UI/RecentAuth.swift.
const val RECENT_AUTH_TITLE = "Confirm it's you"
const val RECENT_AUTH_DESCRIPTION = "Before you download your data, we check it's really you."
const val RECENT_AUTH_FACTOR = "Enter the code from your authenticator app."
const val RECENT_AUTH_FAILED = "Could not confirm it's you. Try again."
const val RECENT_AUTH_CANCELLED = "Passkey check was cancelled. Try again, or use your password."
const val RECENT_AUTH_ACTION_CANCELLED = "Download cancelled."
const val RECENT_AUTH_UNAVAILABLE = "Update your server before downloading your data."
const val RECENT_AUTH_REQUIRED = "Confirm it's you before downloading your data."
const val RECENT_AUTH_PASSKEY_UNAVAILABLE = "Passkeys are unavailable on this device. Use your password."
const val RECENT_AUTH_SHARING_DESCRIPTION = "Before someone else gets access to your records, we check it's really you."
const val RECENT_AUTH_SHARING_REQUIRED = "Confirm it's you before sharing your records."
const val RECENT_AUTH_SHARING_CANCELLED = "Sharing cancelled."
/** Outer bound of a form write that may stop for the proof prompt: long enough for a person.
 *  Each send inside it is bounded by the form deadline ([RecentAuthController.runSharing]). */
const val SHARING_WRITE_DEADLINE_MS = 3_600_000L
val recentAuthCopy = mapOf(
    "RECENT_AUTH_PASSKEY_UNAVAILABLE" to RECENT_AUTH_PASSKEY_UNAVAILABLE,
    "RECENT_AUTH_TITLE" to RECENT_AUTH_TITLE,
    "RECENT_AUTH_DESCRIPTION" to RECENT_AUTH_DESCRIPTION,
    "RECENT_AUTH_FACTOR" to RECENT_AUTH_FACTOR,
    "RECENT_AUTH_FAILED" to RECENT_AUTH_FAILED,
    "RECENT_AUTH_CANCELLED" to RECENT_AUTH_CANCELLED,
    "RECENT_AUTH_ACTION_CANCELLED" to RECENT_AUTH_ACTION_CANCELLED,
    "RECENT_AUTH_UNAVAILABLE" to RECENT_AUTH_UNAVAILABLE,
    "RECENT_AUTH_REQUIRED" to RECENT_AUTH_REQUIRED,
    "RECENT_AUTH_SHARING_DESCRIPTION" to RECENT_AUTH_SHARING_DESCRIPTION,
    "RECENT_AUTH_SHARING_REQUIRED" to RECENT_AUTH_SHARING_REQUIRED,
    "RECENT_AUTH_SHARING_CANCELLED" to RECENT_AUTH_SHARING_CANCELLED,
)

data class RecentAuthOwner(val user_id:String,val family_id:String,val server_origin:String,val session_generation:Long)
class RecentAuthReceipt(val token:String,val expires_at:Double,val owner:RecentAuthOwner) {
    override fun toString()="RecentAuthReceipt([redacted])"
}
sealed interface RecentAuthAction {
    val familyId:String
    data class Archive(override val familyId:String,val passphrase:String?=null,val memberIds:List<String> = emptyList()):RecentAuthAction {override fun toString()="Archive([redacted])"}
    data class Backup(override val familyId:String):RecentAuthAction
    data class Prepare(override val familyId:String,val kind:String):RecentAuthAction
    data class Job(override val familyId:String,val jobId:String):RecentAuthAction
    data class Csv(override val familyId:String,val filters:Map<String,String>):RecentAuthAction
}
class RecentAuthCancelled:java.util.concurrent.CancellationException(RECENT_AUTH_ACTION_CANCELLED)
fun recentAuthRequired(status:Int,code:String?,purpose:String?)=status==428 && code=="recent_auth_required" && purpose=="bulk_egress"
fun sharingAuthRequired(status:Int,code:String?,purpose:String?)=status==428 && code=="recent_auth_required" && purpose=="sharing"
fun shouldRetryRecentAuth(status:Int,code:String?,purpose:String?,retries:Int,ownerMatches:Boolean)=ownerMatches && retries==0 && recentAuthRequired(status,code,purpose)
private fun required(error:Throwable,check:(Int,String?,String?)->Boolean):Boolean {
    val http=error as? HttpException ?:return false
    val detail=peekErrorDetail(http)?.takeIf{it.isJsonObject}?.asJsonObject ?:return false
    fun text(key:String)=detail[key]?.takeIf{it.isJsonPrimitive && it.asJsonPrimitive.isString}?.asString
    return check(http.code(),text("code"),text("purpose"))
}
internal fun recentAuthRequired(error:Throwable):Boolean=required(error){status,code,purpose->recentAuthRequired(status,code,purpose)}
internal fun sharingAuthRequired(error:Throwable):Boolean=required(error){status,code,purpose->sharingAuthRequired(status,code,purpose)}

/** The one sharing receipt: memory only, reusable by its owner until it expires, so several shares
 *  from different screens prompt once. Hosts come and go with their screens; this does not. Never
 *  the bulk slot: the server binds a receipt to its purpose. Cleared with local PHI at session end. */
internal object SharingReceipts {
    @Volatile private var held:RecentAuthReceipt?=null
    fun live(owner:RecentAuthOwner,now:Double)=held?.takeIf{it.owner==owner && it.expires_at>now}
    fun store(receipt:RecentAuthReceipt){held=receipt}
    fun drop(receipt:RecentAuthReceipt){if(held===receipt)held=null}
    fun clear(){held=null}
}
class RecentAuthController(private val getOwner:()->RecentAuthOwner,private val now:()->Double={System.currentTimeMillis()/1000.0},private val onRequired:()->Unit={},private val sendDeadlineMs:Long=com.dossiermd.data.offline.OfflinePolicy.FORM_WRITE_DEADLINE_MS,private val requestProof:suspend(RecentAuthOwner)->RecentAuthReceipt?) {
    private var receipt:RecentAuthReceipt?=null
    private var revision=0L
    fun ownerChanged(){revision++;receipt=null}
    /** Sends first and proves only when the server asks: a held receipt rides along, a typed
     *  sharing 428 opens one prompt and [send] runs once more with the fresh receipt, under the
     *  same closure, so an idempotency key cannot change. Nothing but a sharing 428 is caught, and
     *  a declined proof is a [LocalWriteRefusal]: nothing was stored, the form keeps what was typed.
     *  Each send has its own deadline ([deadlineMs], the form deadline unless a sealed send —
     *  prepare, read every file, Argon2, upload, activate — passes
     *  `OfflinePolicy.LONG_REQUEST_DEADLINE_MS`); the wait for a person has none. TWIN: web
     *  RecentAuthController.runSharing ↔ iOS UI/RecentAuth.swift. */
    suspend fun <T> runSharing(deadlineMs:Long=sendDeadlineMs,send:suspend(String?)->T):T {
        val owner=getOwner();val generation=revision
        val valid={generation==revision && owner==getOwner()}
        val held=SharingReceipts.live(owner,now())
        try{return bounded(deadlineMs){send(held?.token)}}
        catch(e:Exception){if(!sharingAuthRequired(e))throw e;held?.let(SharingReceipts::drop)}
        if(!valid())throw LocalWriteRefusal(RECENT_AUTH_SHARING_CANCELLED)
        if(held!=null)onRequired()
        val proof=try{requestProof(owner)}
        catch(cancelled:RecentAuthCancelled){throw LocalWriteRefusal(RECENT_AUTH_SHARING_CANCELLED)}
        catch(cancelled:kotlinx.coroutines.CancellationException){throw cancelled}
        // The prompt failed, not the share: nothing was sent, so no form may say "unconfirmed".
        catch(e:Exception){throw LocalWriteRefusal(RECENT_AUTH_FAILED)}
        if(proof==null || !valid())throw LocalWriteRefusal(RECENT_AUTH_SHARING_CANCELLED)
        if(proof.owner!=owner || !proof.expires_at.isFinite() || proof.expires_at<=now())throw LocalWriteRefusal(RECENT_AUTH_FAILED)
        SharingReceipts.store(proof)
        try{return bounded(deadlineMs){send(proof.token)}}
        catch(e:Exception){if(!sharingAuthRequired(e))throw e;SharingReceipts.drop(proof);throw LocalWriteRefusal(RECENT_AUTH_SHARING_REQUIRED)}
    }
    // A lost answer may have committed: the plain IOException reads as outcome-unknown everywhere,
    // and FormWriteState's keyed path offers Retry under the same key.
    private suspend fun <T> bounded(deadlineMs:Long,send:suspend()->T):T {
        var out:Result<T>?=null
        kotlinx.coroutines.withTimeoutOrNull(deadlineMs){out=Result.success(send())}
        val answered=out ?:throw java.io.IOException(UNCONFIRMED_WRITE_MESSAGE)
        return answered.getOrThrow()
    }
    suspend fun <T> run(action:RecentAuthAction,perform:suspend(String,RecentAuthAction,()->Boolean)->T):T {
        val owner=getOwner();val generation=revision
        val captured=when(action){is RecentAuthAction.Csv->action.copy(filters=action.filters.toMap());is RecentAuthAction.Archive->action.copy(memberIds=action.memberIds.toList());else->action}
        val valid={generation==revision && owner==getOwner() && owner.family_id==captured.familyId}
        var retries=0
        while(true){
            if(!valid())throw RecentAuthCancelled()
            if(receipt?.let{it.owner==owner && it.expires_at>now()}!=true){
                val proof=try{requestProof(owner)}catch(e:HttpException){if(e.code() in listOf(404,405))throw IllegalStateException(RECENT_AUTH_UNAVAILABLE);throw e}
                if(!valid() || proof==null)throw RecentAuthCancelled()
                if(proof.owner!=owner || !proof.expires_at.isFinite() || proof.expires_at<=now())error(RECENT_AUTH_FAILED)
                receipt=proof
            }
            try{val result=perform(receipt!!.token,captured,valid);if(!valid())throw RecentAuthCancelled();return result}
            catch(e:Exception){if(retries==0 && valid() && recentAuthRequired(e)){receipt=null;onRequired();retries++;continue};throw e}
        }
    }
}
internal fun recentAuthOwner(repo:DossierMDRepository,familyId:String):RecentAuthOwner {
    val owner=repo.tokens.refreshOwner()
    val user=runCatching{val payload=owner?.access?.split('.')?.getOrNull(1) ?:return@runCatching "";JsonParser.parseString(String(android.util.Base64.decode(payload,android.util.Base64.URL_SAFE))).asJsonObject["sub"].asString}.getOrDefault("")
    return RecentAuthOwner(user,familyId,ApiEnvironment.baseUrl,owner?.generation ?: -1L)
}
