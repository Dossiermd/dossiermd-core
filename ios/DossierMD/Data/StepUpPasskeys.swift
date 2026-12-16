import AuthenticationServices
import UIKit
// Assertion only. Twins: Android data/StepUpPasskeys.kt ↔ web lib/useRecentAuth.tsx.
struct StepUpPasskeysUnavailable:Error {}
@MainActor final class StepUpPasskeys:NSObject,ASAuthorizationControllerDelegate,ASAuthorizationControllerPresentationContextProviding {
    private let provider:(([String:Any])async throws->[String:Any]?)?
    private var pending:CheckedContinuation<[String:Any]?,Error>?
    private var controller:ASAuthorizationController?
    init(provider:(([String:Any])async throws->[String:Any]?)?=nil){self.provider=provider}
    func assertion(_ optionsJson:[String:Any])async throws->[String:Any]? {
        if let provider{return try await provider(optionsJson)}
        guard pending==nil,let rp=optionsJson["rpId"] as? String,let challenge=optionsJson["challenge"] as? String,let bytes=Self.decode(challenge) else{throw StepUpPasskeysUnavailable()}
        let request=ASAuthorizationPlatformPublicKeyCredentialProvider(relyingPartyIdentifier:rp).createCredentialAssertionRequest(challenge:bytes)
        request.userVerificationPreference = .required
        request.allowedCredentials=(optionsJson["allowCredentials"] as? [[String:Any]] ?? []).compactMap{row in
            guard let encoded=row["id"] as? String,let id=Self.decode(encoded) else{return nil}
            return ASAuthorizationPlatformPublicKeyCredentialDescriptor(credentialID:id)
        }
        return try await withTaskCancellationHandler(operation:{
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
        guard let value=authorization.credential as? ASAuthorizationPlatformPublicKeyCredentialAssertion else{finish(.failure(StepUpPasskeysUnavailable()));return}
        finish(.success(Self.webAuthnJSON(id:value.credentialID,clientData:value.rawClientDataJSON,authenticatorData:value.rawAuthenticatorData,signature:value.signature,userHandle:value.userID)))
    }
    func authorizationController(controller:ASAuthorizationController,didCompleteWithError error:Error){
        if (error as? ASAuthorizationError)?.code == .canceled{finish(.success(nil))}
        else{finish(.failure(StepUpPasskeysUnavailable()))}
    }
    private func finish(_ result:Result<[String:Any]?,Error>){let reply=pending;pending=nil;controller=nil;reply?.resume(with:result)}
    private static func decode(_ raw:String)->Data?{let text=raw.replacingOccurrences(of:"-",with:"+").replacingOccurrences(of:"_",with:"/");return Data(base64Encoded:text+String(repeating:"=",count:(4-text.count%4)%4))}
    nonisolated static func webAuthnJSON(id:Data,clientData:Data,authenticatorData:Data,signature:Data,userHandle:Data?)->[String:Any]{
        func encoded(_ data:Data)->String{data.base64EncodedString().replacingOccurrences(of:"+",with:"-").replacingOccurrences(of:"/",with:"_").replacingOccurrences(of:"=",with:"")}
        return ["id":encoded(id),"rawId":encoded(id),"type":"public-key","response":["clientDataJSON":encoded(clientData),"authenticatorData":encoded(authenticatorData),"signature":encoded(signature),"userHandle":userHandle.map{encoded($0) as Any} ?? NSNull()]]
    }
}
