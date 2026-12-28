import SwiftUI
import UIKit
import XCTest
@testable import DossierMD
@MainActor final class RecentAuthDialogTests:XCTestCase {
    // TWIN: Android RecentAuthDialogTest; real URLSession refusal through the rendered dialog.
    func testAdmissionRefusalsRetainPasswordAndFactorUntilCancellation() async throws {
        for status in [429,503] {for method in ["password","passkey"] {
            let tokens=TokenStore();try tokens.save(TokenPair(access_token:"access",refresh_token:"refresh",token_type:"bearer"))
            defer{tokens.clear();AuthStubURLProtocol.reset()}
            let config=URLSessionConfiguration.ephemeral;config.protocolClasses=[AuthStubURLProtocol.self]
            let api=ApiService(tokens:tokens,session:URLSession(configuration:config),baseURL:{URL(string:"https://example.test/")!})
            let repo=DossierMDRepository(api:api.provingPasswords(),tokens:tokens)
            AuthStubURLProtocol.reset()
            AuthStubURLProtocol.respond{request in
                if request.url!.path.hasSuffix("2fa/status"){return .init(status:200,contentType:"application/json",body:#"{"enabled":true}"#)}
                if request.url!.path.hasSuffix("passkey/begin"){return .init(status:200,contentType:"application/json",body:#"{"handle":"handle","options":{}}"#)}
                return .init(status:status,contentType:"application/json",body:status==429 ? #"{"detail":{"code":"rate_limited"}}"# : #"{"detail":{"code":"security_store_unavailable"}}"#,headers:["Retry-After":"120"])
            }
            let state=RecentAuthState();state.setFamily("family")
            let host=DecimalFormHost(RecentAuthRetentionHarness(state:state,repo:repo))
            defer{state.cancel();host.close()}
            let action=Task{try? await state.run(.backup("family"),repo:repo,returnFocus:{}){_,_,_ in XCTFail("refused proof cannot download")}}
            try await host.waitFor{state.open && !state.busy && host.fields.count==2}
            try await host.paste("current password",into:host.field("Current password"))
            try await host.paste("123456",into:host.field("Authenticator or recovery code"))
            try await host.activate(method=="password" ? "Confirm":"Use a passkey")
            try await host.waitFor{!state.busy && state.retry.retry(method) != nil}
            XCTAssertEqual(try host.field("Current password").text,"current password")
            XCTAssertEqual(try host.field("Authenticator or recovery code").text,"123456")
            XCTAssertFalse(state.retry.canRetry(method))
            XCTAssertEqual(AuthStubURLProtocol.count(pathSuffix:"/auth/step-up"),1)
            XCTAssertTrue(tokens.hasSession())
            try await host.activate("Cancel");await action.value
            try await host.waitFor{host.fields.isEmpty}
            let reopened=Task{try? await state.run(.backup("family"),repo:repo,returnFocus:{}){_,_,_ in XCTFail("reopening must not submit")}}
            try await host.waitFor{state.open && !state.busy && host.fields.count==2}
            XCTAssertEqual(try host.field("Current password").text,"")
            XCTAssertEqual(try host.field("Authenticator or recovery code").text,"")
            XCTAssertEqual(AuthStubURLProtocol.count(pathSuffix:"/auth/step-up"),1)
            state.cancel();await reopened.value
        }}
    }

    private func scrollView(in view:UIView)->UIScrollView? {
        if let scroll=view as? UIScrollView{return scroll}
        return view.subviews.lazy.compactMap{self.scrollView(in:$0)}.first
    }
    private func action(_ label:String,in root:NSObject)->NSObject? {
        var visited=Set<ObjectIdentifier>()
        func find(_ object:NSObject)->NSObject? {
            guard visited.insert(ObjectIdentifier(object)).inserted else{return nil}
            if object.accessibilityLabel==label && object.accessibilityTraits.contains(.button){return object}
            var children=object.accessibilityElements ?? []
            let count=object.accessibilityElementCount()
            if count>0 && count != NSNotFound {
                children += (0..<count).compactMap{object.accessibilityElement(at:$0)}
            }
            if let view=object as? UIView{children += view.subviews}
            for case let child as NSObject in children{if let found=find(child){return found}}
            return nil
        }
        return find(root)
    }
    private func settle(_ view:UIView) async throws {
        try await Task.sleep(nanoseconds:20_000_000)
        view.layoutIfNeeded()
    }
    /// The keyboard's safe area leaves over several frames: measure only once the layout is still.
    private func settleLayout(_ view:UIView,_ scroll:UIScrollView) async throws {
        var last:[CGRect]=[],still=0
        for _ in 0..<250 {
            try await settle(view)
            let inset=scroll.adjustedContentInset
            let now=[view.safeAreaLayoutGuide.layoutFrame,scroll.frame,CGRect(x:inset.left,y:inset.top,width:inset.right,height:inset.bottom)]
            still=now==last ? still+1 : 0
            last=now
            if still>=10{return}
        }
        XCTFail("The dialog layout did not settle")
    }
    func testActionsAreFullyVisibleAfterScrollingAtPhoneAndLargeTextSizes() async throws {
        for type in [DynamicTypeSize.large,.accessibility3] {
            for factor in [false,true] {for error in [String?.none,RECENT_AUTH_FAILED,RECENT_AUTH_REQUIRED] {
                let host=UIHostingController(rootView:RecentAuthDialog(factorRequired:factor,busy:false,error:error,onPassword:{_,_ in},onPasskey:{_ in},onCancel:{}).environment(\.dynamicTypeSize,type))
                let window=UIWindow(frame:CGRect(x:0,y:0,width:320,height:568))
                window.rootViewController=host;window.makeKeyAndVisible()
                defer{window.isHidden=true}
                try await settle(host.view)
                host.view.endEditing(true)
                try await settle(host.view)
                let scroll=try XCTUnwrap(scrollView(in:host.view))
                try await settleLayout(host.view,scroll)
                XCTAssertLessThanOrEqual(scroll.bounds.height,568)
                if type == .accessibility3 && factor {
                    XCTAssertGreaterThan(scroll.contentSize.height,scroll.bounds.height,"Large text must exercise scrolling")
                }
                for label in ["Show password","Confirm","Use a passkey","Cancel"] {
                    scroll.setContentOffset(CGPoint(x:0,y:-scroll.adjustedContentInset.top),animated:false)
                    try await settle(host.view)
                    // SwiftUI may publish offscreen accessibility elements only after scrolling.
                    for _ in 0..<30 {
                        if action(label,in:host.view) != nil{break}
                        let bottom=max(-scroll.adjustedContentInset.top,scroll.contentSize.height-scroll.bounds.height+scroll.adjustedContentInset.bottom)
                        scroll.setContentOffset(CGPoint(x:0,y:min(bottom,scroll.contentOffset.y+scroll.bounds.height/2)),animated:false)
                        try await settle(host.view)
                    }
                    let element=try XCTUnwrap(action(label,in:host.view),label)
                    let frame=window.screen.coordinateSpace.convert(element.accessibilityFrame,to:window)
                    scroll.scrollRectToVisible(scroll.convert(frame,from:window),animated:false)
                    try await settleLayout(host.view,scroll)
                    let visible=window.bounds.intersection(host.view.convert(host.view.safeAreaLayoutGuide.layoutFrame,to:window)).intersection(scroll.convert(scroll.bounds.inset(by:scroll.adjustedContentInset),to:window))
                    let shown=try XCTUnwrap(action(label,in:host.view),label)
                    let bounds=window.screen.coordinateSpace.convert(shown.accessibilityFrame,to:window)
                    XCTAssertFalse(bounds.isEmpty,label)
                    XCTAssertFalse(visible.isEmpty,label)
                    XCTAssertTrue(visible.contains(bounds),"\(label) at \(type), factor=\(factor): \(bounds) outside \(visible)")
                }
            }}
        }
    }
}

@MainActor private struct RecentAuthRetentionHarness:View {
    @ObservedObject var state:RecentAuthState
    let repo:DossierMDRepository
    private let passkeys=StepUpPasskeys(provider:{_ in ["id":"credential","type":"public-key"]})
    var body:some View {
        if state.open {
            RecentAuthDialog(factorRequired:state.factor,busy:state.busy,error:state.error,
                passwordEnabled:state.ownerCode.canSubmit(state.retry,"password"),passkeyEnabled:state.ownerCode.canSubmit(state.retry,"passkey"),
                onPassword:{password,code in Task{await state.prove(repo,"password",password:password,code:code,passkeys:passkeys)}},
                onPasskey:{code in Task{await state.prove(repo,"passkey",code:code,passkeys:passkeys)}},onCancel:state.cancel)
        }
    }
}
