import SwiftUI

// TWIN: Android ui/EnvironmentUi.kt `AuthEnvironmentControls` + `OwnServerDialog`. The sign-in
// screen's server choice: the two hosted regions (plus Dev in a DEBUG build) and "Your own server",
// which opens `OwnServerSheet` to type a self-hosted server's address. While the own server is
// chosen its host is shown plainly, with the trust warning. Copy: `ServerAddressCopy`.

struct ServerChoiceSection: View {
    @EnvironmentObject var vm: MainViewModel
    @State private var ownServerOpen = false

    var body: some View {
        VStack(spacing: 6) {
            HStack(spacing: 8) {
                Text("Region:").font(.footnote).foregroundStyle(Color.brandMutedFg)
                Menu {
                    ForEach(ApiEnv.presets(), id: \.self) { env in
                        Button { vm.switchEnvironment(env) } label: {
                            if vm.apiEnv == env { Label(env.label, systemImage: "checkmark") } else { Text(env.label) }
                        }
                    }
                    Button {
                        vm.clearOwnServerError()
                        ownServerOpen = true
                    } label: {
                        if vm.apiEnv == .custom {
                            Label(ServerAddressCopy.own_server_label, systemImage: "checkmark")
                        } else {
                            Text(ServerAddressCopy.own_server_label)
                        }
                    }
                    .accessibilityIdentifier("server.own")
                } label: {
                    Text(vm.apiEnv.label).font(.footnote.weight(.semibold))
                }
                .disabled(vm.loggingIn)
            }
            if let host = vm.ownServerHost {
                Text(ServerAddressCopy.signingInTo(host))
                    .font(.subheadline.weight(.semibold))
                    .accessibilityIdentifier("server.host")
                Text(ServerAddressCopy.trust_warning)
                    .font(.footnote)
                    .foregroundStyle(Color.brandMutedFg)
                    .multilineTextAlignment(.center)
            }
        }
        .sheet(isPresented: $ownServerOpen) {
            OwnServerSheet(initial: vm.ownServerHost ?? "", onClose: { ownServerOpen = false })
                .environmentObject(vm)
        }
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
