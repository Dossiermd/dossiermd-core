import AuthenticationServices
import UIKit
// The platform passkey prompts: confirm with a passkey, and add one.
// Twins: Android data/StepUpPasskeys.kt ↔ web lib/useRecentAuth.tsx and SecurityCards.tsx PasskeysCard.
struct StepUpPasskeysUnavailable:Error {}
/// Why this phone could not add a passkey; the message is the copy to show.
struct PasskeyCreateRefused:LocalizedError,Equatable {let message:String;var errorDescription:String?{message}}
@MainActor final class StepUpPasskeys:NSObject,ASAuthorizationControllerDelegate,ASAuthorizationControllerPresentationContextProviding {
    private let provider:(([String:Any])async throws->[String:Any]?)?
    private let creator:(([String:Any])async throws->[String:Any]?)?
    private var pending:CheckedContinuation<[String:Any]?,Error>?
    private var controller:ASAuthorizationController?
    init(provider:(([String:Any])async throws->[String:Any]?)?=nil,creator:(([String:Any])async throws->[String:Any]?)?=nil){self.provider=provider;self.creator=creator}
    func assertion(_ optionsJson:[String:Any])async throws->[String:Any]? {
        if let provider{return try await provider(optionsJson)}
        guard pending==nil,let rp=optionsJson["rpId"] as? String,let challenge=optionsJson["challenge"] as? String,let bytes=Self.decode(challenge) else{throw StepUpPasskeysUnavailable()}
        let request=ASAuthorizationPlatformPublicKeyCredentialProvider(relyingPartyIdentifier:rp).createCredentialAssertionRequest(challenge:bytes)
        request.userVerificationPreference = .required
        request.allowedCredentials=(optionsJson["allowCredentials"] as? [[String:Any]] ?? []).compactMap{row in
            guard let encoded=row["id"] as? String,let id=Self.decode(encoded) else{return nil}
            return ASAuthorizationPlatformPublicKeyCredentialDescriptor(credentialID:id)
        }
        return try await perform(request)
    }
    /// The new credential's registration JSON, or nil when the person closed the prompt.
    func create(_ optionsJson:[String:Any])async throws->[String:Any]? {
        if let creator{return try await creator(optionsJson)}
        guard pending==nil,let rp=(optionsJson["rp"] as? [String:Any])?["id"] as? String,
              let user=optionsJson["user"] as? [String:Any],let name=user["name"] as? String,
              let userID=(user["id"] as? String).flatMap(Self.decode),
              let challenge=(optionsJson["challenge"] as? String).flatMap(Self.decode) else{throw PasskeyCreateRefused(message:PASSKEY_CREATE_FAILED)}
        let request=ASAuthorizationPlatformPublicKeyCredentialProvider(relyingPartyIdentifier:rp)
            .createCredentialRegistrationRequest(challenge:challenge,name:name,userID:userID)
        request.userVerificationPreference = .required
        if #available(iOS 17.4,*){
            request.excludedCredentials=(optionsJson["excludeCredentials"] as? [[String:Any]] ?? []).compactMap{row in
                (row["id"] as? String).flatMap(Self.decode).map(ASAuthorizationPlatformPublicKeyCredentialDescriptor.init(credentialID:))
            }
        }
        do{return try await perform(request)}
        catch let error as PasskeyCreateRefused{throw error}
        catch let error as CancellationError{throw error}
        catch{throw PasskeyCreateRefused(message:PASSKEY_CREATE_FAILED)}
    }
    private func perform(_ request:ASAuthorizationRequest)async throws->[String:Any]? {
        try await withTaskCancellationHandler(operation:{
            try await withCheckedThrowingContinuation{continuation in
                pending=continuation
                let controller=ASAuthorizationController(authorizationRequests:[request]);self.controller=controller
                controller.delegate=self;controller.presentationContextProvider=self;controller.performRequests()
            }
        },onCancel:{Task{@MainActor in self.finish(.failure(CancellationError()))}})
    }
    func presentationAnchor(for controller:ASAuthorizationController)->ASPresentationAnchor {
        UIApplication.shared.connectedScenes.compactMap{$0 as? UIWindowScene}.flatMap{ $0.windows }.first{$0.isKeyWindow} ?? ASPresentationAnchor()
    }
    func authorizationController(controller:ASAuthorizationController,didCompleteWithAuthorization authorization:ASAuthorization){
        if let value=authorization.credential as? ASAuthorizationPlatformPublicKeyCredentialRegistration{
            guard let attestation=value.rawAttestationObject else{finish(.failure(StepUpPasskeysUnavailable()));return}
            finish(.success(Self.registrationJSON(id:value.credentialID,clientData:value.rawClientDataJSON,attestation:attestation)));return
        }
        guard let value=authorization.credential as? ASAuthorizationPlatformPublicKeyCredentialAssertion else{finish(.failure(StepUpPasskeysUnavailable()));return}
        finish(.success(Self.webAuthnJSON(id:value.credentialID,clientData:value.rawClientDataJSON,authenticatorData:value.rawAuthenticatorData,signature:value.signature,userHandle:value.userID)))
    }
    func authorizationController(controller:ASAuthorizationController,didCompleteWithError error:Error){
        if (error as? ASAuthorizationError)?.code == .canceled{finish(.success(nil))}
        else if #available(iOS 18.0,*),(error as? ASAuthorizationError)?.code == .matchedExcludedCredential{finish(.failure(PasskeyCreateRefused(message:PASSKEY_ALREADY_ADDED)))}
        else{finish(.failure(StepUpPasskeysUnavailable()))}
    }
    private func finish(_ result:Result<[String:Any]?,Error>){let reply=pending;pending=nil;controller=nil;reply?.resume(with:result)}
    private static func decode(_ raw:String)->Data?{let text=raw.replacingOccurrences(of:"-",with:"+").replacingOccurrences(of:"_",with:"/");return Data(base64Encoded:text+String(repeating:"=",count:(4-text.count%4)%4))}
    nonisolated static func registrationJSON(id:Data,clientData:Data,attestation:Data)->[String:Any]{
        ["id":encoded(id),"rawId":encoded(id),"type":"public-key","response":["clientDataJSON":encoded(clientData),"attestationObject":encoded(attestation)]]
    }
    nonisolated private static func encoded(_ data:Data)->String{data.base64EncodedString().replacingOccurrences(of:"+",with:"-").replacingOccurrences(of:"/",with:"_").replacingOccurrences(of:"=",with:"")}
    nonisolated static func webAuthnJSON(id:Data,clientData:Data,authenticatorData:Data,signature:Data,userHandle:Data?)->[String:Any]{
        return ["id":encoded(id),"rawId":encoded(id),"type":"public-key","response":["clientDataJSON":encoded(clientData),"authenticatorData":encoded(authenticatorData),"signature":encoded(signature),"userHandle":userHandle.map{encoded($0) as Any} ?? NSNull()]]
    }
}
