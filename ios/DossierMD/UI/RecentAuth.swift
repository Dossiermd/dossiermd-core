import Foundation
import SwiftUI
import UIKit
// Twins: web/src/lib/recentAuth.ts ↔ Android ui/RecentAuth.kt.
let RECENT_AUTH_TITLE = "Confirm it's you"
let RECENT_AUTH_DESCRIPTION = "Before you download your data, we check it's really you."
let RECENT_AUTH_FACTOR = "Enter the code from your authenticator app."
let RECENT_AUTH_FAILED = "Could not confirm it's you. Try again."
let RECENT_AUTH_CANCELLED = "Passkey check was cancelled. Try again, or use your password."
let RECENT_AUTH_ACTION_CANCELLED = "Download cancelled."
let RECENT_AUTH_UNAVAILABLE = "Update your server before downloading your data."
let RECENT_AUTH_REQUIRED = "Confirm it's you before downloading your data."
let RECENT_AUTH_PASSKEY_UNAVAILABLE = "Passkeys are unavailable on this device. Use your password."
let RECENT_AUTH_SHARING_DESCRIPTION = "Before someone else gets access to your records, we check it's really you."
let RECENT_AUTH_SHARING_REQUIRED = "Confirm it's you before sharing your records."
let RECENT_AUTH_SHARING_CANCELLED = "Sharing cancelled."
/// Outer bound of a form write that may stop for the proof prompt: long enough for a person.
/// Each send inside it is bounded by the form deadline (``RecentAuthController/runSharing(send:)``).
let SHARING_WRITE_DEADLINE: TimeInterval = 3_600
let recentAuthCopy: [String:String] = [
    "RECENT_AUTH_PASSKEY_UNAVAILABLE": RECENT_AUTH_PASSKEY_UNAVAILABLE,
    "RECENT_AUTH_TITLE": RECENT_AUTH_TITLE,
    "RECENT_AUTH_DESCRIPTION": RECENT_AUTH_DESCRIPTION,
    "RECENT_AUTH_FACTOR": RECENT_AUTH_FACTOR,
    "RECENT_AUTH_FAILED": RECENT_AUTH_FAILED,
    "RECENT_AUTH_CANCELLED": RECENT_AUTH_CANCELLED,
    "RECENT_AUTH_ACTION_CANCELLED": RECENT_AUTH_ACTION_CANCELLED,
    "RECENT_AUTH_UNAVAILABLE": RECENT_AUTH_UNAVAILABLE,
    "RECENT_AUTH_REQUIRED": RECENT_AUTH_REQUIRED,
    "RECENT_AUTH_SHARING_DESCRIPTION": RECENT_AUTH_SHARING_DESCRIPTION,
    "RECENT_AUTH_SHARING_REQUIRED": RECENT_AUTH_SHARING_REQUIRED,
    "RECENT_AUTH_SHARING_CANCELLED": RECENT_AUTH_SHARING_CANCELLED,
]

struct RecentAuthOwner:Equatable {
    let user_id:String
    let family_id:String
    let server_origin:String
    let session_generation:Int
}
struct RecentAuthReceipt:CustomStringConvertible,CustomDebugStringConvertible {
    let token:String
    let expires_at:Double
    let owner:RecentAuthOwner
    var description:String{"RecentAuthReceipt([redacted])"}
    var debugDescription:String{description}
}
enum RecentAuthAction {
    case archive(String,String?,[String])
    case backup(String)
    case prepare(String,String)
    case job(String,String)
    case csv(String,[String:String])
    var familyId:String {switch self{case .archive(let family,_,_),.backup(let family),.prepare(let family,_),.job(let family,_),.csv(let family,_):return family}}
}
struct RecentAuthCancelled:Error {}
func recentAuthRequired(_ status:Int,_ code:String?,_ purpose:String?)->Bool {status==428 && code=="recent_auth_required" && purpose=="bulk_egress"}
func shouldRetryRecentAuth(_ status:Int,_ code:String?,_ purpose:String?,_ retries:Int,_ ownerMatches:Bool)->Bool {ownerMatches && retries==0 && recentAuthRequired(status,code,purpose)}
func recentAuthRequired(_ error:Error)->Bool {guard let error=error as? ApiError else{return false};return recentAuthRequired(error.status,error.structuredDetail?["code"] as? String,error.structuredDetail?["purpose"] as? String)}
func sharingAuthRequired(_ status:Int,_ code:String?,_ purpose:String?)->Bool {status==428 && code=="recent_auth_required" && purpose=="sharing"}
func sharingAuthRequired(_ error:Error)->Bool {guard let error=error as? ApiError else{return false};return sharingAuthRequired(error.status,error.structuredDetail?["code"] as? String,error.structuredDetail?["purpose"] as? String)}

/// The one sharing receipt: memory only, reusable by its owner until it expires, so several shares
/// from different screens prompt once. Hosts come and go with their sheets; this does not. Never the
/// bulk slot: the server binds a receipt to its purpose. Cleared by `LocalPHI.clearAll` at session end.
/// TWIN: Android ui/RecentAuth.kt SharingReceipts.
final class SharingReceipts:@unchecked Sendable {
    static let shared=SharingReceipts()
    private let lock=NSLock()
    private var held:RecentAuthReceipt?
    func live(_ owner:RecentAuthOwner,_ now:Double)->RecentAuthReceipt? {lock.lock();defer{lock.unlock()};guard let held,held.owner==owner,held.expires_at>now else{return nil};return held}
    func store(_ receipt:RecentAuthReceipt){lock.lock();defer{lock.unlock()};held=receipt}
    func drop(_ receipt:RecentAuthReceipt){lock.lock();defer{lock.unlock()};if held?.token==receipt.token{held=nil}}
    func clear(){lock.lock();defer{lock.unlock()};held=nil}
}
@MainActor final class RecentAuthController {
    private let getOwner:()->RecentAuthOwner
    private let now:()->Double
    private let requestProof:(RecentAuthOwner) async throws->RecentAuthReceipt?
    private let onRequired:()->Void
    private let sendDeadline:TimeInterval
    private var receipt:RecentAuthReceipt?
    private var revision=0
    init(getOwner:@escaping()->RecentAuthOwner,now:@escaping()->Double={Date().timeIntervalSince1970},onRequired:@escaping()->Void={},sendDeadline:TimeInterval=OfflinePolicy.formWriteDeadline,requestProof:@escaping(RecentAuthOwner)async throws->RecentAuthReceipt?){self.getOwner=getOwner;self.now=now;self.onRequired=onRequired;self.sendDeadline=sendDeadline;self.requestProof=requestProof}
    func ownerChanged(){revision += 1;receipt=nil}
    /// Sends first and proves only when the server asks: a held receipt rides along, a typed
    /// sharing 428 opens one prompt and `send` runs once more with the fresh receipt, under the same
    /// closure, so an idempotency key cannot change. Nothing but a sharing 428 is caught, and a
    /// declined proof is a `LocalWriteRefusal`: nothing was stored, the form keeps what was typed.
    /// Each send has its own deadline (`deadline`, the form deadline unless a sealed send —
    /// prepare, read every file, Argon2, upload, activate — passes `OfflinePolicy.longRequestDeadline`);
    /// the wait for a person has none. TWIN: web RecentAuthController.runSharing ↔ Android ui/RecentAuth.kt.
    func runSharing<T:Sendable>(deadline:TimeInterval?=nil,send:@escaping @Sendable(String?)async throws->T) async throws->T {
        let sendDeadline=deadline ?? self.sendDeadline
        let owner=getOwner(),start=revision
        let valid={self.revision==start && self.getOwner()==owner}
        let held=SharingReceipts.shared.live(owner,now())
        do {return try await boundedFormWrite(deadline:sendDeadline){try await send(held?.token)}}
        catch {guard sharingAuthRequired(error) else{throw error};if let held{SharingReceipts.shared.drop(held)}}
        guard valid() else{throw LocalWriteRefusal(message:RECENT_AUTH_SHARING_CANCELLED)}
        if held != nil{onRequired()}
        let proof:RecentAuthReceipt?
        do {proof=try await requestProof(owner)}
        catch is RecentAuthCancelled{throw LocalWriteRefusal(message:RECENT_AUTH_SHARING_CANCELLED)}
        catch is CancellationError{throw CancellationError()}
        // The prompt failed, not the share: nothing was sent, so no form may say "unconfirmed".
        catch{throw LocalWriteRefusal(message:RECENT_AUTH_FAILED)}
        guard let proof,valid() else{throw LocalWriteRefusal(message:RECENT_AUTH_SHARING_CANCELLED)}
        guard proof.owner==owner,proof.expires_at.isFinite,proof.expires_at>now() else{throw LocalWriteRefusal(message:RECENT_AUTH_FAILED)}
        SharingReceipts.shared.store(proof)
        do {return try await boundedFormWrite(deadline:sendDeadline){try await send(proof.token)}}
        catch {guard sharingAuthRequired(error) else{throw error};SharingReceipts.shared.drop(proof);throw LocalWriteRefusal(message:RECENT_AUTH_SHARING_REQUIRED)}
    }
    func run<T>(_ action:RecentAuthAction,perform:(String,RecentAuthAction,@escaping()->Bool)async throws->T) async throws->T {
        let owner=getOwner(),revision=self.revision
        let valid={self.revision==revision && self.getOwner()==owner && action.familyId==owner.family_id}
        var retries=0
        while true {
            guard valid() else{throw RecentAuthCancelled()}
            if receipt?.owner != owner || (receipt?.expires_at ?? 0)<=now() {
                let proof:RecentAuthReceipt?
                do {proof=try await requestProof(owner)}catch let error as ApiError where [404,405].contains(error.status){throw RepositoryError(RECENT_AUTH_UNAVAILABLE)}
                guard valid(),let proof else{throw RecentAuthCancelled()}
                guard proof.owner==owner,proof.expires_at.isFinite,proof.expires_at>now() else{throw RepositoryError(RECENT_AUTH_FAILED)}
                receipt=proof
            }
            do {let result=try await perform(receipt!.token,action,valid);guard valid() else{throw RecentAuthCancelled()};return result}
            catch {if retries==0 && valid() && recentAuthRequired(error){receipt=nil;retries += 1;onRequired();continue};throw error}
        }
    }
}
func recentAuthOwner(_ repo:DossierMDRepository,_ family:String)->RecentAuthOwner {
    let owner=repo.tokens.refreshOwner()
    let encoded=owner?.access?.split(separator:".").dropFirst().first.map(String.init) ?? ""
    let padded=encoded.replacingOccurrences(of:"-",with:"+").replacingOccurrences(of:"_",with:"/") + String(repeating:"=",count:(4-encoded.count%4)%4)
    let payload=Data(base64Encoded:padded).flatMap{try? JSONSerialization.jsonObject(with:$0) as? [String:Any]}
    return RecentAuthOwner(user_id:payload?["sub"] as? String ?? "",family_id:family,server_origin:Network.baseURL.absoluteString,session_generation:owner?.generation ?? -1)
}
@MainActor final class RecentAuthState:ObservableObject {
    @Published var open=false
    @Published var busy=false
    @Published var factor=false
    @Published var passkeyOffered=true
    @Published var error:String? {didSet{if let error{announceRecentAuth(error)}}}
    @Published var announcement:String?
    let retry=AuthRetryState()
    let ownerCode=SigninLinkState()
    private var pending:CheckedContinuation<RecentAuthReceipt?,Error>?
    private var capturedOwner:RecentAuthOwner?
    private var promptIdentity=UUID()
    private var controller:RecentAuthController?
    private var family=""
    private let purpose:String
    private var sharing:Bool{purpose=="sharing"}
    init(purpose:String="bulk_egress"){self.purpose=purpose}
    func setFamily(_ value:String){if family != value{dispose();family=value}}
    /// The ONE sharing helper: pass the receipt to the api call's `stepUpToken`. A declined prompt
    /// surfaces as a `LocalWriteRefusal`; the form that asked says so.
    func runSharing<T:Sendable>(_ repo:DossierMDRepository,deadline:TimeInterval?=nil,send:@escaping @Sendable(String?)async throws->T) async throws->T {
        if capturedOwner==nil{error=nil}
        ensureController(repo)
        return try await controller!.runSharing(deadline:deadline,send:send)
    }
    private func ensureController(_ repo:DossierMDRepository) {
        if controller==nil {controller=RecentAuthController(getOwner:{[weak self] in recentAuthOwner(repo,self?.family ?? "")},onRequired:{[weak self] in guard let self else{return};self.error=self.sharing ? RECENT_AUTH_SHARING_REQUIRED:RECENT_AUTH_REQUIRED},requestProof:{[weak self] owner in guard let self else{return nil};return try await self.prompt(repo,owner)})}
    }
    func run<T>(_ action:RecentAuthAction,repo:DossierMDRepository,returnFocus:@escaping()->Void,perform:(String,RecentAuthAction,@escaping()->Bool)async throws->T) async throws->T {
        if capturedOwner==nil{error=nil;announcement=nil}
        ensureController(repo)
        let owner=recentAuthOwner(repo,family)
        defer{DispatchQueue.main.async{[weak self] in if let self,!self.open,recentAuthOwner(repo,self.family)==owner{returnFocus()}}}
        return try await controller!.run(action,perform:perform)
    }
    private func prompt(_ repo:DossierMDRepository,_ owner:RecentAuthOwner) async throws->RecentAuthReceipt? {
        guard capturedOwner==nil else{throw RepositoryError(RECENT_AUTH_FAILED)}
        let identity=UUID();promptIdentity=identity
        capturedOwner=owner;busy=true;open=true
        do {
            let status=try await repo.api.twofaStatus()
            guard promptIdentity==identity else{throw RecentAuthCancelled()}
            factor=status.enabled;passkeyOffered=status.has_passkey != false;busy=false
        } catch {
            guard promptIdentity==identity else{throw RecentAuthCancelled()}
            open=false;busy=false;capturedOwner=nil
            if let api=error as? ApiError,[404,405].contains(api.status){throw RepositoryError(RECENT_AUTH_FAILED)}
            throw error
        }
        guard promptIdentity==identity,capturedOwner==owner else{throw RecentAuthCancelled()}
        return try await withCheckedThrowingContinuation{pending=$0}
    }
    func cancel(){
        ownerCode.clear()
        let wasPending=capturedOwner != nil || pending != nil
        promptIdentity=UUID()
        let reply=pending;pending=nil;capturedOwner=nil;open=false;busy=false;retry.clearAll()
        reply?.resume(returning:nil)
        // A declined share says so in the form that asked; only a download has nowhere else to say it.
        if wasPending,!sharing{announcement=RECENT_AUTH_ACTION_CANCELLED;announceRecentAuth(RECENT_AUTH_ACTION_CANCELLED)}
    }
    func dispose(){controller?.ownerChanged();cancel();controller=nil;announcement=nil}
    /// A mailed code lifts the wait for the password only: a passkey never spends it.
    /// TWIN: Android ui/RecentAuthDialog.kt ↔ web useRecentAuth.tsx.
    func allowed(_ method:String)->Bool{method=="password" ? ownerCode.canSubmit(retry,method) : !ownerCode.busy && retry.canRetry(method)}
    func prove(_ repo:DossierMDRepository,_ method:String,password:String?=nil,code:String?=nil,passkeys:StepUpPasskeys) async {
        guard let owner=capturedOwner,!busy,allowed(method) else{return}
        let identity=promptIdentity,login=repo.tokens.formEpoch()
        busy=true;error=nil
        defer{if promptIdentity==identity{busy=false}}
        do {
            var body=StepUpRequest(family_id:owner.family_id,current_password:password,totp_code:code,purpose:purpose)
            if method=="passkey" {
                let begin=try await repo.api.stepUpPasskeyBegin(StepUpPasskeyBeginRequest(family_id:owner.family_id,purpose:purpose))
                guard promptIdentity==identity,capturedOwner==owner else{return}
                let raw=try JSONEncoder().encode(begin.options)
                let options=(try JSONSerialization.jsonObject(with:raw)) as? [String:Any] ?? [:]
                try await HiddenShell.awaitUnlocked(repo.tokens,login:login)
                guard promptIdentity==identity,capturedOwner==owner else{return}
                let result=try await passkeys.assertion(options)
                guard promptIdentity==identity,capturedOwner==owner else{return}
                guard let assertion=result else{error=RECENT_AUTH_CANCELLED;return}
                body.passkey_handle=begin.handle
                body.credential=try JSONDecoder().decode([String:JSONValue].self,from:JSONSerialization.data(withJSONObject:assertion))
            }
            guard promptIdentity==identity,capturedOwner==owner,recentAuthOwner(repo,family)==owner else{return}
            let request=body
            let proof=try await method=="password" ? ownerCode.perform(repo,request) { sent in
                try await boundedFormWrite { try await repo.api.stepUp(sent) }
            } : boundedFormWrite { try await repo.api.stepUp(request) }
            guard promptIdentity==identity,capturedOwner==owner,recentAuthOwner(repo,family)==owner else{return}
            let date=ISO8601DateFormatter();date.formatOptions=[.withInternetDateTime,.withFractionalSeconds]
            let expiry=date.date(from:proof.expires_at) ?? ISO8601DateFormatter().date(from:proof.expires_at)
            guard let expiry else{throw RepositoryError(RECENT_AUTH_FAILED)}
            let reply=pending;pending=nil;capturedOwner=nil;open=false;ownerCode.clear();retry.clearAll()
            reply?.resume(returning:RecentAuthReceipt(token:proof.step_up_token,expires_at:expiry.timeIntervalSince1970,owner:owner))
        }catch{
            guard !(error is CancellationError),promptIdentity==identity,capturedOwner==owner,recentAuthOwner(repo,family)==owner else{return}
            if let api=error as? ApiError,[404,405].contains(api.status){let reply=pending;pending=nil;capturedOwner=nil;open=false;reply?.resume(throwing:api)}
            else{retry.record(method,error);if isPasskeyRequired(error){passkeyOffered=true};self.error=retry.message(method) ?? (error is StepUpPasskeysUnavailable ? RECENT_AUTH_PASSKEY_UNAVAILABLE : reauthFactorMessage(error) ?? (error as? ApiError)?.detail ?? RECENT_AUTH_FAILED)}
        }
    }
}
@MainActor func announceRecentAuth(_ message:String){announce(message)}
private struct RecentAuthHost:ViewModifier {
    @ObservedObject var state:RecentAuthState
    let repo:DossierMDRepository
    let familyId:String
    var description=RECENT_AUTH_DESCRIPTION
    @State private var passkeys=StepUpPasskeys()
    func body(content:Content)->some View {
        content.sheet(isPresented:$state.open){
            RecentAuthProofSheet(state:state,repo:repo,passkeys:passkeys,description:description).interactiveDismissDisabled()
        }.onAppear{state.setFamily(familyId)}.onChange(of:familyId){state.setFamily($0)}.onDisappear{state.dispose()}
        // A proof belongs to the unlocked session that asked for it, so a prompt does not outlive a lock.
        .onReceive(NotificationCenter.default.publisher(for:TokenStore.sessionBoundaryChanged,object:repo.tokens).receive(on:DispatchQueue.main)){_ in if state.open{state.cancel()}}
    }
}
private struct RecentAuthProofSheet:View {
    @ObservedObject var state:RecentAuthState
    @ObservedObject var retry:AuthRetryState
    let repo:DossierMDRepository
    let passkeys:StepUpPasskeys
    let description:String
    init(state:RecentAuthState,repo:DossierMDRepository,passkeys:StepUpPasskeys,description:String){self.state=state;self.retry=state.retry;self.repo=repo;self.passkeys=passkeys;self.description=description}
    var body:some View{SigninLinkScope(state:state.ownerCode){RecentAuthDialog(factorRequired:state.factor,busy:state.busy,error:retry.message("password") ?? retry.message("passkey") ?? state.error,passwordEnabled:state.allowed("password"),passkeyEnabled:state.allowed("passkey"),onPassword:{password,code in Task{await state.prove(repo,"password",password:password,code:code,passkeys:passkeys)}},onPasskey:{code in Task{await state.prove(repo,"passkey",code:code,passkeys:passkeys)}},onCancel:state.cancel,ownerCode:state.ownerCode,repo:repo,description:description,ownerNeeded:!state.ownerCode.hasGrant && !(retry.canRetry("password") && retry.canRetry("passkey")),passkeyOffered:state.passkeyOffered)}}
}
extension View {
    func recentAuthHost(_ state:RecentAuthState,repo:DossierMDRepository,familyId:String)->some View{modifier(RecentAuthHost(state:state,repo:repo,familyId:familyId))}
    /// The sharing prompt, hosted inside the sheet the share was asked from: SwiftUI will not present
    /// a second sheet from a view already presenting one, so each form hosts its own. The receipt it
    /// earns outlives this host (`SharingReceipts`). TWIN: web SharingAuthHost ↔ Android rememberSharingAuth.
    func sharingAuthHost(_ state:RecentAuthState,repo:DossierMDRepository,familyId:String)->some View{modifier(RecentAuthHost(state:state,repo:repo,familyId:familyId,description:RECENT_AUTH_SHARING_DESCRIPTION))}
}
