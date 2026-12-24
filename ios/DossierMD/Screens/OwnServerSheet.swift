import SwiftUI

// TWIN: Android ui/EnvironmentUi.kt `ServerLine` + `ServerStep` + `OwnServerDialog`. The server
// choice: the two hosted regions (plus Dev in a DEBUG build) and "Your own server", which opens
// `OwnServerSheet` to type a self-hosted server's address. Copy: `ServerAddressCopy`.

/// The sign-in form's last line: which server the form signs in to, and the way to change it.
struct ServerLine: View {
    @EnvironmentObject var vm: MainViewModel
    let onChange: () -> Void

    var body: some View {
        // An own server's address is always shown in full: the person must see where the password goes.
        let server = vm.ownServerHost.map(ServerAddressCopy.signingInTo) ?? "Server: \(vm.apiEnv.label)"
        VStack(alignment: .leading, spacing: 4) {
            Button(action: onChange) {
                HStack(spacing: 8) {
                    AuthNote(server).multilineTextAlignment(.leading)
                    Spacer(minLength: 0)
                    Text("Change").font(.subheadline.weight(.medium))
                }
                .frame(minHeight: 44)
                .contentShape(Rectangle())
            }
            .disabled(vm.loggingIn)
            .accessibilityLabel("\(server). Change")
            .accessibilityIdentifier("server.line")
            // ADR-0066: this warning stands where the password is typed.
            if vm.ownServerHost != nil { AuthNote(ServerAddressCopy.trust_warning) }
        }
    }
}

struct ServerStep: View {
    @EnvironmentObject var vm: MainViewModel
    let onBack: () -> Void
    @State private var ownServerOpen = false

    var body: some View {
        AuthStep("Choose your server",
                 intro: "Your account and records stay on the server you pick. Accounts are not shared between servers.",
                 onBack: onBack) {
            VStack(alignment: .leading, spacing: 0) {
                ForEach(ApiEnv.presets(), id: \.self) { env in
                    row(env.label, selected: vm.apiEnv == env) { vm.switchEnvironment(env) }
                }
                row(ServerAddressCopy.own_server_label, selected: vm.apiEnv == .custom) {
                    vm.clearOwnServerError()
                    ownServerOpen = true
                }
                .accessibilityIdentifier("server.own")
            }
            if let host = vm.ownServerHost {
                Text(ServerAddressCopy.signingInTo(host))
                    .font(.subheadline.weight(.semibold))
                    .accessibilityIdentifier("server.host")
                AuthNote(ServerAddressCopy.trust_warning)
            }
            Button("Done", action: onBack).buttonStyle(CoverButtonStyle())
            Text("Encrypted with a key unique to your family")
                .font(.subheadline)
                .foregroundStyle(Cover.muted)
                .accessibilityHint("DossierMD's service can decrypt data to run features you use. Access goes through an audited boundary. Keep-private items are excluded from sharing and the assistant.")
        }
        .sheet(isPresented: $ownServerOpen) {
            OwnServerSheet(initial: vm.ownServerHost ?? "", onClose: { ownServerOpen = false })
                .environmentObject(vm)
        }
    }

    private func row(_ label: String, selected: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(spacing: 12) {
                Image(systemName: selected ? "largecircle.fill.circle" : "circle")
                    .font(.title3)
                    .foregroundStyle(selected ? Cover.mint : Cover.muted)
                    .accessibilityHidden(true)
                Text(label).foregroundStyle(Cover.paper)
                Spacer(minLength: 0)
            }
            .frame(minHeight: 48)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel(label)
        .accessibilityAddTraits(selected ? .isSelected : [])
    }
}

/// "Connect to your own server": the address, the trust warning, and Connect, which checks the
/// server before choosing it.
struct OwnServerSheet: View {
    @EnvironmentObject var vm: MainViewModel
    let initial: String
    let onClose: () -> Void
    @State private var address = ""

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    Text(ServerAddressCopy.dialog_body)
                    TextField(ServerAddressCopy.address_label, text: $address,
                              prompt: Text(ServerAddressCopy.address_placeholder))
                        .keyboardType(.URL)
                        .textContentType(.URL)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .submitLabel(.go)
                        .onSubmit(connect)
                        .disabled(vm.ownServerChecking)
                        .accessibilityLabel(ServerAddressCopy.address_label)
                        .accessibilityIdentifier("server.address")
                    Text(ServerAddressCopy.trust_warning).font(.footnote.weight(.semibold))
                    if let error = vm.ownServerError {
                        Text(error)
                            .font(.footnote)
                            .foregroundStyle(Color.brandDestructive)
                            .accessibilityIdentifier("server.error")
                    }
                }
            }
            .navigationTitle(ServerAddressCopy.dialog_title)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button(ServerAddressCopy.cancel, action: onClose).disabled(vm.ownServerChecking)
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(vm.ownServerChecking ? ServerAddressCopy.checking : ServerAddressCopy.connect, action: connect)
                        .disabled(vm.ownServerChecking)
                        .accessibilityIdentifier("server.connect")
                }
            }
        }
        .interactiveDismissDisabled(vm.ownServerChecking)
        .onAppear { address = initial }
    }

    private func connect() {
        vm.connectOwnServer(address, onConnected: onClose)
    }
}
