import SwiftUI
// Twins: web/components/RecentAuthDialog.tsx ↔ Android ui/RecentAuthDialog.kt.
// `passkeyOffered`: false once the account is known to have no passkey.
// `ownerCode`: the emailed sign-in code lifts a wait after too many tries and never replaces the
// password, so with `ownerNeeded` it appears only when there is a wait, then stays until close.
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
    var ownerNeeded=true
    var passkeyOffered=true
    @State private var ownerShown=false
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
                HStack(spacing:0){
                Group{if visible{TextField("Current password",text:$password)}else{SecureField("Current password",text:$password)}}
                    .textContentType(.password).focused($keyboardFocus).accessibilityFocused($voiceOverFocus).accessibilityLabel("Current password").textFieldStyle(.plain)
                Button{visible.toggle()}label:{Image(systemName:visible ? "eye.slash":"eye").frame(minWidth:44,minHeight:44)}.disabled(busy).accessibilityLabel(visible ? "Hide password":"Show password")
                }.padding(.leading,8).overlay(RoundedRectangle(cornerRadius:6).stroke(Color(.separator)))
                if factorRequired{Text(RECENT_AUTH_FACTOR);TextField("Authenticator or recovery code",text:$code).textContentType(.oneTimeCode).accessibilityLabel("Authenticator or recovery code")}
                if let error{Text(error).foregroundStyle(Color.brandDestructive).accessibilityLabel(error)}
                if ownerNeeded || ownerShown,let ownerCode,let repo{SigninCodeEntry(repo:repo,state:ownerCode,disabled:busy)}
                Button{onPassword(password,code.isEmpty ? nil:code)}label:{Text("Confirm").frame(maxWidth:.infinity)}.buttonStyle(.borderedProminent).disabled(busy || !passwordEnabled || password.isEmpty || (factorRequired && code.isEmpty)).accessibilityLabel("Confirm")
                if passkeyOffered || error==PASSKEY_REQUIRED{Button{onPasskey(code.isEmpty ? nil:code)}label:{Text("Use a passkey").frame(maxWidth:.infinity)}.buttonStyle(.bordered).disabled(busy || !passkeyEnabled || (factorRequired && code.isEmpty)).accessibilityLabel("Use a passkey").accessibilityFocused($passkeyFocus)}
                Button(action:onCancel){Text("Cancel").frame(maxWidth:.infinity)}.accessibilityLabel("Cancel")
            }.padding().textFieldStyle(.roundedBorder)
        }.accessibilityElement(children:.contain).accessibilityLabel(RECENT_AUTH_TITLE)
        .onChange(of:ownerNeeded,initial:true){_,needed in if needed{ownerShown=true}}
        .onAppear{keyboardFocus=true;voiceOverFocus=true}.onDisappear{password="";code=""}
        // A passkey-only account was asked for its passkey; the next step is that button.
        .onChange(of:error){_,value in if value==PASSKEY_REQUIRED && passkeyEnabled{keyboardFocus=false;passkeyFocus=true}}
    }
}
