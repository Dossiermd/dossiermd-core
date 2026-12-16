import SwiftUI
// Twins: web/components/RecentAuthDialog.tsx ↔ Android ui/RecentAuthDialog.kt.
// Retain credentials through admission refusals; clear on completion/cancellation via onDisappear.
struct RecentAuthDialog:View {
    let factorRequired:Bool
    let busy:Bool
    let error:String?
    var passwordEnabled=true
    var passkeyEnabled=true
    let onPassword:(String,String?)->Void
    let onPasskey:(String?)->Void
    let onCancel:()->Void
    var ownerCode:SigninLinkState?=nil
    var repo:DossierMDRepository?=nil
    var description=RECENT_AUTH_DESCRIPTION
    @State private var password=""
    @State private var code=""
    @State private var visible=false
    @FocusState private var keyboardFocus:Bool
    @AccessibilityFocusState private var voiceOverFocus:Bool
    @AccessibilityFocusState private var passkeyFocus:Bool
    var body:some View {
        ScrollView {
            VStack(alignment:.leading,spacing:16){
                Text(RECENT_AUTH_TITLE).font(.title2).accessibilityAddTraits(.isHeader)
                Text(description)
                Group{if visible{TextField("Current password",text:$password)}else{SecureField("Current password",text:$password)}}
                    .textContentType(.password).focused($keyboardFocus).accessibilityFocused($voiceOverFocus).accessibilityLabel("Current password")
                Button(visible ? "Hide password":"Show password"){visible.toggle()}.accessibilityLabel(visible ? "Hide password":"Show password")
                if factorRequired{Text(RECENT_AUTH_FACTOR);TextField("Authenticator or recovery code",text:$code).textContentType(.oneTimeCode).accessibilityLabel("Authenticator or recovery code")}
                if let ownerCode,let repo{SigninCodeEntry(repo:repo,state:ownerCode,disabled:busy)}
                if let error{Text(error).foregroundStyle(Color.brandDestructive).accessibilityLabel(error)}
                Button("Confirm"){onPassword(password,code.isEmpty ? nil:code)}.disabled(busy || !passwordEnabled || password.isEmpty || (factorRequired && code.isEmpty)).accessibilityLabel("Confirm")
                Button("Use a passkey"){onPasskey(code.isEmpty ? nil:code)}.disabled(busy || !passkeyEnabled || (factorRequired && code.isEmpty)).accessibilityLabel("Use a passkey").accessibilityFocused($passkeyFocus)
                Button("Cancel",action:onCancel).accessibilityLabel("Cancel")
            }.padding().textFieldStyle(.roundedBorder)
        }.accessibilityElement(children:.contain).accessibilityLabel(RECENT_AUTH_TITLE)
        .onAppear{keyboardFocus=true;voiceOverFocus=true}.onDisappear{password="";code=""}
        // A passkey-only account was asked for its passkey; the next step is that button.
        .onChange(of:error){_,value in if value==PASSKEY_REQUIRED && passkeyEnabled{keyboardFocus=false;passkeyFocus=true}}
    }
}
